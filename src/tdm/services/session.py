"""One logged-in connection. Both interfaces use the same transaction and failure rules."""

from collections.abc import Callable
from typing import LiteralString, TypeVar, cast

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from tdm.hub import Hub, HubError

T = TypeVar("T")
ISOLATION_LEVELS: dict[str, LiteralString] = {
    "read committed": "READ COMMITTED",
    "repeatable read": "REPEATABLE READ",
    "serializable": "SERIALIZABLE",
}

LOCK_GONE = ("Hugging Face was already changed, but the database may not have saved it:"
             " check before going on (Hugging Face keeps the file's history).")


class Problem(Exception):
    """A message suitable for either interface."""


def first_line(problem: BaseException) -> str:
    return (str(problem).strip().splitlines() or [type(problem).__name__])[0]


def one(cursor: psycopg.Cursor) -> tuple:
    row = cursor.fetchone()
    if row is None:
        raise Problem("Expected one result from PostgreSQL.")
    return row


class Session:
    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.isolation = "read committed"
        self.read_only = False

    def connected(self) -> bool:
        return not (self.conn.closed or self.conn.broken)

    def in_transaction(self) -> bool:
        return self.conn.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR)

    def require_idle(self) -> None:
        if self.in_transaction():
            raise Problem("Commit or rollback your transaction first: this command runs as its own transaction.")

    def mode(self) -> str:
        return self.isolation + (", read only" if self.read_only else "")

    def begin_sql(self, isolation: str | None = None) -> sql.Composed:
        level = isolation or self.isolation
        if level not in ISOLATION_LEVELS:
            raise Problem("Choose a valid isolation level.")
        access: LiteralString = "READ ONLY" if self.read_only else "READ WRITE"
        return sql.SQL("BEGIN ISOLATION LEVEL {} {}").format(sql.SQL(ISOLATION_LEVELS[level]), sql.SQL(access))

    def set_defaults(self, level: str, read_only: bool) -> None:
        """Use the same options for explicit transactions and PostgreSQL's automatic ones."""
        self.require_idle()
        if level not in ISOLATION_LEVELS:
            raise Problem("Choose a valid isolation level.")
        access: LiteralString = "READ ONLY" if read_only else "READ WRITE"
        self.conn.execute(sql.SQL("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL {}, {}").format(
            sql.SQL(ISOLATION_LEVELS[level]), sql.SQL(access)
        ))
        self.isolation, self.read_only = level, read_only

    def editor_sql(self, text: str) -> psycopg.Cursor:
        """Let PostgreSQL handle a whole editor buffer, including scripts with their own BEGIN.
        Adding an outer COMMIT could save work the user wanted to leave open.
        """
        try:
            return self.conn.execute(cast(LiteralString, text))
        except psycopg.Error as error:
            raise Problem(self.describe(error)) from error

    def begin(self) -> str:
        if self.in_transaction():
            raise Problem("A transaction is already open: commit or rollback it first.")
        self.conn.execute(self.begin_sql())
        return f"Transaction started ({self.mode()})."

    def commit(self) -> str:
        if not self.in_transaction():
            raise Problem("No transaction is open.")
        failed = self.conn.info.transaction_status == TransactionStatus.INERROR
        self.conn.execute("COMMIT")
        if failed:
            return "Rolled back: the transaction had an error, so nothing was saved."
        return "Committed: changes saved."

    def rollback(self, name: str | None = None) -> str:
        if not self.in_transaction():
            raise Problem("No transaction is open.")
        if name is None:
            self.conn.execute("ROLLBACK")
            return "Rolled back: nothing was saved."
        self.conn.execute(sql.SQL("ROLLBACK TO SAVEPOINT {}").format(sql.Identifier(name)))
        return f"Rolled back to savepoint {name}."

    def savepoint(self, name: str) -> str:
        if not self.in_transaction():
            raise Problem("Savepoints only work inside a transaction: type begin first.")
        self.conn.execute(sql.SQL("SAVEPOINT {}").format(sql.Identifier(name)))
        return f"Savepoint {name} set."

    def describe(self, problem: BaseException) -> str:
        if isinstance(problem, psycopg.Error) and not self.connected():
            return "Lost the connection to the database. Type exit and log in again."
        if isinstance(problem, psycopg.Error):
            message = f"Error: {problem.diag.message_primary or problem}"
            if problem.diag.message_hint:
                message += f"\nHint: {problem.diag.message_hint}"
        elif isinstance(problem, KeyboardInterrupt):
            message = "Query cancelled."
        else:
            return f"Error: {first_line(problem)}"
        if self.conn.info.transaction_status == TransactionStatus.INERROR:
            message += "\nThe transaction failed: type rollback (or rollback to <savepoint>) to go on."
        return message

    def execute(self, query: str, params: list | dict | None = None) -> psycopg.Cursor:
        """Execute user SQL as the logged-in user. Pass application values separately."""
        own_transaction = not self.in_transaction()
        if own_transaction:
            self.conn.execute(self.begin_sql())
        try:
            # SQL editor and prompt intentionally accept SQL text, as in psql.
            # Application data is always supplied separately in params.
            cursor = self.conn.execute(cast(LiteralString, query), params)
        except (psycopg.Error, KeyboardInterrupt) as error:
            if own_transaction and self.connected():
                self.conn.execute("ROLLBACK")
                raise Problem(self.describe(error) + "\nRolled back: nothing was saved.") from error
            raise Problem(self.describe(error)) from error
        if own_transaction:
            try:
                self.conn.execute("COMMIT")
            except psycopg.Error as error:
                raise Problem(self.describe(error) + "\nNothing was saved.") from error
        return cursor

    def require(self, check: LiteralString, refusal: str) -> None:
        if not one(self.conn.execute(check))[0]:
            raise Problem(refusal)

    def hub(self, write: bool = False) -> Hub:
        try:
            return Hub(write)
        except HubError as problem:
            raise Problem(str(problem)) from problem
        except (OSError, KeyError) as problem:
            raise Problem(f"Can't read the Hugging Face settings in configs/connections.yaml: {first_line(problem)}") from problem

    def atomic(self, steps: Callable[[list[Callable]], T], begin: sql.Composed | LiteralString) -> T:
        """Restore files before unlocking a patient. If the lock is gone, never overwrite a later edit."""
        self.require_idle()
        undo: list[Callable] = []
        self.conn.execute(begin)
        try:
            result = steps(undo)
        except (Exception, KeyboardInterrupt) as problem:
            if undo and not self.still_connected():
                raise Problem(self.describe(problem) + "\n" + LOCK_GONE) from problem
            not_put_back = self.put_back(undo)
            if self.connected() and self.in_transaction():
                self.conn.execute("ROLLBACK")
            message = self.describe(problem)
            if not_put_back:
                message += f"\nError: couldn't put the file on Hugging Face back as it was: {not_put_back}"
                message += "\nRolled back in the database, but put the file back by hand (Hugging Face keeps its history)."
            else:
                if undo:
                    message += "\nThe file on Hugging Face was put back as it was."
                message += "\nRolled back: nothing was saved."
            raise Problem(message) from problem
        try:
            self.conn.execute("COMMIT")
        except (psycopg.Error, KeyboardInterrupt) as error:
            raise Problem(self.describe(error) + ("\n" + LOCK_GONE if undo else "")) from error
        return result

    def still_connected(self) -> bool:
        """Ask the database whether the session is still there (a broken connection only shows when it's used)."""
        try:
            self.conn.execute("SELECT 1")
        except psycopg.Error:   # also fails inside a failed transaction, but then the connection is still fine
            pass
        return self.connected()

    def put_back(self, undo: list[Callable]) -> str | None:
        """Put the files on Hugging Face back as they were. Gives the problem if it fails."""
        for step in undo:
            try:
                step()
            except (Exception, KeyboardInterrupt) as problem:  # noqa: BLE001 (any failure: file or network; Ctrl+C)
                return first_line(problem)
        return None
