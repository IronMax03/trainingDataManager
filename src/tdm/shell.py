"""The interactive `tdm>` prompt.

A line that starts with a tdm command (help, begin, commit, ...) runs that command's `do_<name>` method.
Anything else that looks like SQL is sent to PostgreSQL. SQL can take several lines and ends with ";".
"""

import cmd
import getpass
import shlex
from pathlib import Path
from typing import TextIO

import polars as pl
import psycopg
from psycopg.pq import TransactionStatus

from tdm.db import PROJECT_ROLES, project_role
from tdm.results import format_table, save_table, to_table
from tdm.services import downloads, patients, recordings, users
from tdm.services.session import ISOLATION_LEVELS, Problem, Session, first_line, one

try:
    import readline  # line editing and the Up-arrow history (missing on Windows)
except ImportError:
    readline = None

# First words that mark a line as SQL even before its closing ";"
SQL_WORDS = {
    "select", "insert", "update", "delete", "with", "create", "alter", "drop", "grant", "revoke",
    "truncate", "explain", "show", "set", "reset", "values", "table", "call", "do", "analyze",
    "vacuum", "comment", "lock", "refresh",
}


class Shell(cmd.Cmd):
    doc_header = "Commands (type help <command> for details):"

    def __init__(self, conn: psycopg.Connection, stdout: TextIO | None = None) -> None:
        super().__init__(stdout=stdout)   # all output goes to self.stdout (the screen, or a test's buffer)
        self.conn = conn
        self.conn.add_notice_handler(self.show_notice)
        self.sql_lines: list[str] = []      # SQL being typed, until a line ends with ";"
        self.session = Session(conn)
        self.last_result: pl.DataFrame | None = None   # what the save command writes
        self.update_prompt()

    def say(self, text: str) -> None:
        print(text, file=self.stdout)

    def say_done(self, text: str) -> None:
        """Say what was done, and that it still needs a commit if the user opened a transaction."""
        self.say(text + (" It is saved when you commit." if self.session.in_transaction() else ""))

    # ---- Reading what the user types

    def run(self) -> None:
        """Show the prompt until exit. Ctrl+C drops a half-typed line instead of quitting, like psql."""
        while True:
            try:
                self.cmdloop()
                return
            except KeyboardInterrupt:
                self.say("")
                self.sql_lines.clear()
                self.update_prompt()

    def onecmd(self, line: str) -> bool:
        if line == "EOF":   # Ctrl+D
            self.say("")
            return self.do_exit("")
        try:
            command = None if self.sql_lines else self.as_command(line)
            if command:
                stop = super().onecmd(command)
            elif self.sql_lines or self.is_sql(line):
                stop = self.add_sql_line(line)
            else:
                stop = super().onecmd(line)   # an empty line, or an unknown command
        except Problem as error:
            self.say(str(error))
            stop = False
        except psycopg.Error as error:
            self.say(self.session.describe(error))
            stop = False
        except Exception as problem:  # noqa: BLE001 (anything unexpected: a message, never a stack trace)
            self.say(f"Error: {first_line(problem)}")
            stop = False
        self.update_prompt()
        return stop

    def as_command(self, line: str) -> str | None:
        """The line with its first word in lowercase, if that word is a tdm command ("COMMIT;" -> "commit;")."""
        first, _, rest = line.strip().partition(" ")
        if first and hasattr(self, f"do_{first.rstrip(';').lower()}"):
            return f"{first.lower()} {rest}".strip()
        return None

    def is_sql(self, line: str) -> bool:
        words = line.split()
        return bool(words) and (words[0].lower() in SQL_WORDS or line.rstrip().endswith(";"))

    def add_sql_line(self, line: str) -> bool:
        self.sql_lines.append(line)
        if line.rstrip().endswith(";"):
            text = "\n".join(self.sql_lines)
            self.sql_lines.clear()
            self.run_sql(text)
        return False

    def emptyline(self) -> bool:
        return False   # by default cmd would repeat the last command

    def default(self, line: str) -> None:
        self.say(f"Unknown command: {line.split()[0]}. Type help to see the commands (and end SQL with ;).")

    # ---- Running SQL

    def run_sql(self, text: str) -> None:
        self.show(self.session.execute(text))

    def show(self, cursor: psycopg.Cursor) -> None:
        """Print each result: a table when there are rows, otherwise what PostgreSQL did ("INSERT 0 1")."""
        while True:
            if cursor.description is not None:
                self.last_result = to_table(cursor)
                self.say(format_table(self.last_result))
            elif cursor.statusmessage:
                self.say(cursor.statusmessage)
            if not cursor.nextset():
                return

    def show_notice(self, notice: psycopg.errors.Diagnostic) -> None:
        self.say(f"{notice.severity}: {notice.message_primary}")   # e.g. NOTICE: table "x" does not exist, skipping

    def update_prompt(self) -> None:
        if self.sql_lines:
            self.prompt = "...> "   # waiting for the rest of the SQL
        else:
            status = self.conn.info.transaction_status
            mark = {TransactionStatus.INTRANS: "*", TransactionStatus.INERROR: "!"}.get(status, "")
            self.prompt = f"tdm{mark}> "

    # ---- Commands

    def do_help(self, arg: str) -> None:
        """Show the commands, or details about one: help <command>"""
        super().do_help(arg)
        if not arg:
            self.say("To run SQL, type it and end it with ; (it can take several lines).\n")

    def do_begin(self, arg: str) -> None:
        """Start a transaction. Nothing is saved until commit, and rollback undoes it all."""
        self.say(self.session.begin())

    def do_commit(self, arg: str) -> None:
        """Save everything done since begin."""
        self.say(self.session.commit())

    def do_rollback(self, arg: str) -> None:
        """Undo everything since begin. "rollback to <name>" only undoes what came after savepoint <name>."""
        words = _words(arg)
        if words[1:2] and words[1].lower() == "savepoint":   # also accept SQL's "rollback to savepoint <name>"
            del words[1]
        if not words:
            self.say(self.session.rollback())
        elif len(words) == 2 and words[0].lower() == "to":
            self.say(self.session.rollback(words[1]))
        else:
            self.say("Usage: rollback   or   rollback to <savepoint>")

    def do_savepoint(self, arg: str) -> None:
        """Mark a point in the transaction to come back to with "rollback to <name>". Usage: savepoint <name>"""
        words = _words(arg)
        if len(words) != 1:
            self.say("Usage: savepoint <name>")
        else:
            self.say(self.session.savepoint(words[0]))

    def do_isolation(self, arg: str) -> None:
        """Isolation level of the next transactions: read committed (default), repeatable read or serializable."""
        level = " ".join(_words(arg)).lower()
        if level and level not in ISOLATION_LEVELS:
            self.say(f"Choose one of: {', '.join(ISOLATION_LEVELS)}.")
            return
        if level:
            self.session.isolation = level
        self.say(f"Next transactions: {self.session.mode()}.")

    def do_readonly(self, arg: str) -> None:
        """Make the next transactions read-only (readonly on) or normal again (readonly off)."""
        choice = " ".join(_words(arg)).lower()
        if choice not in ("", "on", "off"):
            self.say("Usage: readonly on   or   readonly off")
            return
        if choice:
            self.session.read_only = choice == "on"
        self.say(f"Next transactions: {self.session.mode()}.")

    def do_script(self, arg: str) -> None:
        """Run an SQL file as one transaction: everything in it is saved, or nothing. Usage: script <file.sql>"""
        name = arg.strip().rstrip(";")
        if not name:
            self.say("Usage: script <file.sql>")
            return
        path = Path(name).expanduser()
        try:
            text = path.read_text()
        except OSError as error:
            self.say(f"Can't read {path}: {error.strerror}.")
            return
        if not text.strip():
            self.say(f"{path} is empty.")
            return
        self.run_sql(text)

    def do_save(self, arg: str) -> None:
        """Save the last query result to a file. Usage: save <file.csv>  or  save <file.parquet>"""
        name = arg.strip().rstrip(";")
        if not name:
            self.say("Usage: save <file.csv>  or  save <file.parquet>")
            return
        if self.last_result is None:
            self.say("Nothing to save yet: run a query first.")
            return
        path = Path(name).expanduser()
        try:
            save_table(self.last_result, path)
        except (ValueError, OSError, pl.exceptions.PolarsError) as error:
            self.say(f"Can't save: {error}")
            return
        self.say(f"Saved {self.last_result.height} rows to {path}.")

    # ---- Users. PostgreSQL checks who may do this: only admin may call the functions in
    #      sql/03_user_management.sql.

    def do_users(self, arg: str) -> None:
        """List the users and their group."""
        self.show(users.listing(self.session))

    def do_adduser(self, arg: str) -> None:
        """Add a user, who then logs in with the password you choose (admin only). Usage: adduser <name> <group>"""
        words = _words(arg)
        if len(words) != 2:
            self.say(f"Usage: adduser <name> <group>   (group: {', '.join(PROJECT_ROLES)})")
            return
        name, group = words
        if group not in PROJECT_ROLES:
            self.say(f"Choose a group: {', '.join(PROJECT_ROLES)}.")
            return
        try:
            password = getpass.getpass(f"Password for {name}: ")
            again = getpass.getpass("Type it again: ")
        except (EOFError, KeyboardInterrupt):
            self.say("\nCancelled.")
            return
        self.say_done(users.create(self.session, name, group, password, again))

    def do_removeuser(self, arg: str) -> None:
        """Remove a user: they can't log in any more (admin only). Usage: removeuser <name>"""
        words = _words(arg)
        if len(words) != 1:
            self.say("Usage: removeuser <name>")
            return
        self.say_done(users.remove(self.session, words[0]))

    def do_setgroup(self, arg: str) -> None:
        """Move a user to another group (admin only). Usage: setgroup <name> <group>"""
        words = _words(arg)
        if len(words) != 2:
            self.say(f"Usage: setgroup <name> <group>   (group: {', '.join(PROJECT_ROLES)})")
            return
        name, group = words
        if group not in PROJECT_ROLES:
            self.say(f"Choose a group: {', '.join(PROJECT_ROLES)}.")
            return
        self.say_done(users.set_group(self.session, name, group))

    # ---- Patients

    def do_addpatient(self, arg: str) -> None:
        """Add a patient (admin and medical_user). Their personal data is stored encrypted."""
        patient_id = patients.register(self.session, self.ask_patient)
        self.say_done(f"Added patient {patient_id}. Their personal data is stored encrypted.")

    def ask_patient(self) -> dict[str, str]:
        if readline:
            readline.set_auto_history(False)   # keep the answers out of the Up-arrow history
        try:
            sex = input("Sex (F, M or U): ").strip().upper()
            name = input("Name: ").strip()
            address = input("Address (Enter to skip): ").strip()
            birth_date = input("Date of birth, YYYY-MM-DD (Enter to skip): ").strip()
            hospital_no = input("Hospital number (Enter to skip): ").strip()
            return {"sex": sex, "name": name, "address": address, "birth_date": birth_date, "hospital_no": hospital_no}
        except (EOFError, KeyboardInterrupt) as error:
            raise Problem("\nCancelled.") from error
        finally:
            if readline:
                readline.set_auto_history(True)

    def do_addrecording(self, arg: str) -> None:
        """Add an .edf recording to a patient (admin, medical_user): its details and seizures go to the
        database, its signal to the patient's parquet file. Usage: addrecording <patient id> <file.edf>"""
        parsed = _id_and_file(arg)
        if not parsed or parsed[1].suffix.lower() != ".edf":
            self.say("Usage: addrecording <patient id> <file.edf>")
            return
        patient_id, edf = parsed
        self.say(recordings.add(self.session, patient_id, edf, self.ask_age))

    def do_removerecording(self, arg: str) -> None:
        """Remove a recording (admin, medical_user): its details and seizures from the database, its signal
        from the patient's parquet file. Usage: removerecording <recording id>"""
        words = _words(arg)
        if len(words) != 1 or not words[0].isdecimal():
            self.say("Usage: removerecording <recording id>")
            return
        recording_id = int(words[0])
        self.say(recordings.remove(self.session, recording_id))

    def ask_age(self) -> str:
        try:
            return input("Patient's age at this recording, in years: ")
        except (EOFError, KeyboardInterrupt) as error:
            raise Problem("\nCancelled.") from error

    # ---- Processed files (.npy): only on Hugging Face, the database doesn't change

    def do_addnpy(self, arg: str) -> None:
        """Upload a patient's processed .npy file, replacing the old one (admin, developer).
        Usage: addnpy <patient id> <file.npy>"""
        parsed = _id_and_file(arg)
        if not parsed or parsed[1].suffix.lower() != ".npy":
            self.say("Usage: addnpy <patient id> <file.npy>")
            return
        patient_id, npy = parsed
        self.say(recordings.upload_npy(self.session, patient_id, npy))

    def do_removenpy(self, arg: str) -> None:
        """Delete a patient's processed .npy file (admin, developer). Usage: removenpy <patient id>"""
        words = _words(arg)
        if len(words) != 1 or not words[0].isdecimal():
            self.say("Usage: removenpy <patient id>")
            return
        patient_id = int(words[0])
        self.say(recordings.remove_npy(self.session, patient_id))

    # ---- Download

    def do_download(self, arg: str) -> None:
        """Download the data into a folder (default: downloads): the database tables as parquet files and
        the signal files. Personal data is included, decrypted, only if PostgreSQL lets you read it.
        Usage: download [folder]"""
        try:
            words = shlex.split(arg.strip().rstrip(";")) or ["downloads"]
        except ValueError:   # a quote that isn't closed
            words = []
        if len(words) != 1:
            self.say("Usage: download [folder]")
            return
        folder = Path(words[0]).expanduser()
        self.say(downloads.download(self.session, folder))

    def do_whoami(self, arg: str) -> None:
        """Show who you are logged in as, your project role, and which database you are on."""
        user = one(self.conn.execute("SELECT current_user"))[0]
        self.say(f"{user} ({project_role(self.conn)}) on {self.conn.info.host}/{self.conn.info.dbname}")

    def do_exit(self, arg: str) -> bool:
        """Leave tdm. A transaction that is still open is rolled back."""
        if self.session.in_transaction() and self.session.connected():
            self.conn.execute("ROLLBACK")
            self.say("The open transaction was rolled back.")
        return True

    do_quit = do_exit


def _words(arg: str) -> list[str]:
    return arg.replace(";", " ").split()


def _id_and_file(arg: str) -> tuple[int, Path] | None:
    """"3 my\\ file.edf" -> (3, Path("my file.edf")): an ID, then a file name (quoted or with \\ before spaces)."""
    try:
        words = shlex.split(arg.strip().rstrip(";"))
    except ValueError:   # a quote that isn't closed
        return None
    if len(words) != 2 or not words[0].isdecimal():
        return None
    return int(words[0]), Path(words[1]).expanduser()
