"""The interactive `tdm>` prompt.

A line that starts with a tdm command (help, begin, commit, ...) runs that command's `do_<name>` method.
Anything else that looks like SQL is sent to PostgreSQL. SQL can take several lines and ends with ";".
"""

import cmd
import getpass
import os
import shlex
import shutil
import tempfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TextIO

import numpy as np
import polars as pl
import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from tdm.db import PROJECT_ROLES, project_role
from tdm.hub import Hub, HubError
from tdm.recordings import (
    add_to_parquet,
    edf_info,
    remove_from_parquet,
    seizures_in,
    sha256_of,
)
from tdm.results import format_table, save_table, to_table

try:
    import readline  # line editing and the Up-arrow history (missing on Windows)
except ImportError:
    readline = None

ISOLATION_LEVELS = ["read committed", "repeatable read", "serializable"]

# A new patient: the clinical part in `patient`, the personal part encrypted in `patient_identity`.
# One statement, so both rows are saved or neither. Names start with public. so that nobody's own
# function or table with the same name is used instead (it could catch the key).
ADD_PATIENT = """
WITH new_patient AS (
    INSERT INTO public.patient (sex) VALUES (%(sex)s) RETURNING patient_id
), identity AS (
    INSERT INTO public.patient_identity (patient_id, name_enc, address_enc, birth_date_enc, hospital_no_enc)
    SELECT patient_id,
           public.pgp_sym_encrypt(%(name)s, %(key)s),
           public.pgp_sym_encrypt(%(address)s, %(key)s),
           public.pgp_sym_encrypt(%(birth_date)s, %(key)s),
           public.pgp_sym_encrypt(%(hospital_no)s, %(key)s)
    FROM new_patient
)
SELECT patient_id FROM new_patient
"""

ADD_RECORDING = """
INSERT INTO public.recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels, age_years)
VALUES (%(patient_id)s, %(source_uri)s, %(sha256)s, %(duration_s)s, %(sample_rate_hz)s, %(n_channels)s, %(age_years)s)
RETURNING recording_id
"""

# What download saves about the patients: the clinical part for everyone, plus the personal part
# (decrypted with the key) for those PostgreSQL lets read patient_identity.
PATIENTS = "SELECT patient_id, sex, raw_file_path FROM public.patient ORDER BY patient_id"
PATIENTS_WITH_PERSONAL_DATA = """
SELECT p.patient_id, p.sex, p.raw_file_path,
       public.pgp_sym_decrypt(i.name_enc, %(key)s) AS name,
       public.pgp_sym_decrypt(i.address_enc, %(key)s) AS address,
       public.pgp_sym_decrypt(i.birth_date_enc, %(key)s) AS birth_date,
       public.pgp_sym_decrypt(i.hospital_no_enc, %(key)s) AS hospital_no
FROM public.patient p LEFT JOIN public.patient_identity i USING (patient_id)
ORDER BY p.patient_id
"""

RECORDINGS = "SELECT * FROM public.recording ORDER BY recording_id"
# Without source_uri: the original file name could contain a name, so developers can't read that column
RECORDINGS_CLINICAL = (
    "SELECT recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years"
    " FROM public.recording ORDER BY recording_id"
)

# Run the checks that would otherwise wait for COMMIT now: once Hugging Face is changed, the commit must not fail
CHECK_NOW = "SET CONSTRAINTS ALL IMMEDIATE"

LOCK_GONE = ("Hugging Face was already changed, but the database may not have saved it:"
             " check before going on (Hugging Face keeps the file's history).")

KEY_MISSING = "Put the team's encryption key in .env as TDM_DATA_KEY (at least 16 characters, see README)."

# First words that mark a line as SQL even before its closing ";"
SQL_WORDS = {
    "select", "insert", "update", "delete", "with", "create", "alter", "drop", "grant", "revoke",
    "truncate", "explain", "show", "set", "reset", "values", "table", "call", "do", "analyze",
    "vacuum", "comment", "lock", "refresh",
}


class Refused(Exception):
    """Why a command can't go on. The message is written for the user."""


class Shell(cmd.Cmd):
    doc_header = "Commands (type help <command> for details):"

    def __init__(self, conn: psycopg.Connection, stdout: TextIO | None = None) -> None:
        super().__init__(stdout=stdout)   # all output goes to self.stdout (the screen, or a test's buffer)
        self.conn = conn
        self.conn.add_notice_handler(self.show_notice)
        self.sql_lines: list[str] = []      # SQL being typed, until a line ends with ";"
        self.isolation = "read committed"   # PostgreSQL's default
        self.read_only = False
        self.last_result: pl.DataFrame | None = None   # what the save command writes
        self.update_prompt()

    def say(self, text: str) -> None:
        print(text, file=self.stdout)

    def say_done(self, text: str) -> None:
        """Say what was done, and that it still needs a commit if the user opened a transaction."""
        self.say(text + (" It is saved when you commit." if self.in_transaction() else ""))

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
        except psycopg.Error as error:
            self.report(error)
            stop = False
        except Exception as problem:  # noqa: BLE001 (anything unexpected: a message, never a stack trace)
            self.say(f"Error: {_first_line(problem)}")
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
        cursor = self.run_in_transaction(text)
        if cursor:
            self.show(cursor)

    def run_in_transaction(self, query: str, params: list | dict | None = None) -> psycopg.Cursor | None:
        """Run a query inside a transaction: the one the user opened with begin, or else a new one
        that is committed at the end. If anything fails, that new transaction is rolled back and
        the problem is explained. Gives the result, or None if it failed."""
        own_transaction = not self.in_transaction()
        if own_transaction:
            self.conn.execute(self.begin_sql())

        try:
            cursor = self.conn.execute(query, params)
        except (psycopg.Error, KeyboardInterrupt) as problem:   # KeyboardInterrupt = Ctrl+C
            if own_transaction and self.connected():
                self.conn.execute("ROLLBACK")
            self.report(problem)
            if own_transaction and self.connected():
                self.say("Rolled back: nothing was saved.")
            return None

        if own_transaction:
            try:
                self.conn.execute("COMMIT")
            except psycopg.Error as error:   # e.g. a serializable transaction that conflicts with another
                self.report(error)
                self.say("Nothing was saved.")
                return None
        return cursor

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

    def report(self, problem: BaseException) -> None:
        """Explain what went wrong in a line or two, never a stack trace."""
        if not self.connected():
            self.say("Lost the connection to the database. Type exit and log in again.")
            return
        if isinstance(problem, psycopg.Error):
            self.say(f"Error: {problem.diag.message_primary or problem}")
            if problem.diag.message_hint:
                self.say(f"Hint: {problem.diag.message_hint}")
        else:
            self.say("Query cancelled.")
        if self.conn.info.transaction_status == TransactionStatus.INERROR:
            self.say("The transaction failed: type rollback (or rollback to <savepoint>) to go on.")

    def show_notice(self, notice: psycopg.errors.Diagnostic) -> None:
        self.say(f"{notice.severity}: {notice.message_primary}")   # e.g. NOTICE: table "x" does not exist, skipping

    # ---- Transaction state

    def connected(self) -> bool:
        return not (self.conn.closed or self.conn.broken)

    def in_transaction(self) -> bool:
        return self.conn.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR)

    def begin_sql(self, isolation: str | None = None) -> str:
        access = "READ ONLY" if self.read_only else "READ WRITE"
        return f"BEGIN ISOLATION LEVEL {(isolation or self.isolation).upper()} {access}"

    def mode(self) -> str:
        return self.isolation + (", read only" if self.read_only else "")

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
        if self.in_transaction():
            self.say("A transaction is already open: commit or rollback it first.")
            return
        self.conn.execute(self.begin_sql())
        self.say(f"Transaction started ({self.mode()}).")

    def do_commit(self, arg: str) -> None:
        """Save everything done since begin."""
        if not self.in_transaction():
            self.say("No transaction is open.")
            return
        failed = self.conn.info.transaction_status == TransactionStatus.INERROR
        self.conn.execute("COMMIT")   # PostgreSQL rolls back instead if the transaction had an error
        if failed:
            self.say("Rolled back: the transaction had an error, so nothing was saved.")
        else:
            self.say("Committed: changes saved.")

    def do_rollback(self, arg: str) -> None:
        """Undo everything since begin. "rollback to <name>" only undoes what came after savepoint <name>."""
        words = _words(arg)
        if words[1:2] and words[1].lower() == "savepoint":   # also accept SQL's "rollback to savepoint <name>"
            del words[1]
        if not self.in_transaction():
            self.say("No transaction is open.")
        elif not words:
            self.conn.execute("ROLLBACK")
            self.say("Rolled back: nothing was saved.")
        elif len(words) == 2 and words[0].lower() == "to":
            self.conn.execute(sql.SQL("ROLLBACK TO SAVEPOINT {}").format(sql.Identifier(words[1])))
            self.say(f"Rolled back to savepoint {words[1]}.")
        else:
            self.say("Usage: rollback   or   rollback to <savepoint>")

    def do_savepoint(self, arg: str) -> None:
        """Mark a point in the transaction to come back to with "rollback to <name>". Usage: savepoint <name>"""
        words = _words(arg)
        if len(words) != 1:
            self.say("Usage: savepoint <name>")
        elif not self.in_transaction():
            self.say("Savepoints only work inside a transaction: type begin first.")
        else:
            self.conn.execute(sql.SQL("SAVEPOINT {}").format(sql.Identifier(words[0])))
            self.say(f"Savepoint {words[0]} set.")

    def do_isolation(self, arg: str) -> None:
        """Isolation level of the next transactions: read committed (default), repeatable read or serializable."""
        level = " ".join(_words(arg)).lower()
        if level and level not in ISOLATION_LEVELS:
            self.say(f"Choose one of: {', '.join(ISOLATION_LEVELS)}.")
            return
        if level:
            self.isolation = level
        self.say(f"Next transactions: {self.mode()}.")

    def do_readonly(self, arg: str) -> None:
        """Make the next transactions read-only (readonly on) or normal again (readonly off)."""
        choice = " ".join(_words(arg)).lower()
        if choice not in ("", "on", "off"):
            self.say("Usage: readonly on   or   readonly off")
            return
        if choice:
            self.read_only = choice == "on"
        self.say(f"Next transactions: {self.mode()}.")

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
        self.show(self.conn.execute(
            "SELECT u.rolname AS name, g.rolname AS \"group\" FROM pg_roles u"
            " JOIN pg_auth_members m ON m.member = u.oid"
            " JOIN pg_roles g ON g.oid = m.roleid"
            " WHERE u.rolcanlogin AND NOT u.rolsuper AND NOT u.rolcreaterole"   # not the database owner
            " AND g.rolname = ANY(%s)"
            " ORDER BY g.rolname, u.rolname",
            [PROJECT_ROLES],
        ))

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
        password = self.new_password(f"Password for {name}: ")
        if password:
            self.change_users("SELECT public.create_user(%s, %s, %s)", [name, password, group], f"Added {name} to {group}.")

    def do_removeuser(self, arg: str) -> None:
        """Remove a user: they can't log in any more (admin only). Usage: removeuser <name>"""
        words = _words(arg)
        if len(words) != 1:
            self.say("Usage: removeuser <name>")
            return
        self.change_users("SELECT public.drop_user(%s)", words, f"Removed {words[0]}.")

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
        self.change_users("SELECT public.change_group(%s, %s)", words, f"{name} is now in {group}.")

    def new_password(self, prompt: str) -> str | None:
        """Ask for a new password twice, without showing it. It travels over the encrypted connection,
        and PostgreSQL keeps only a hash of it. (Neon refuses passwords that are already hashed.)"""
        try:
            password = getpass.getpass(prompt)
            again = getpass.getpass("Type it again: ")
        except (EOFError, KeyboardInterrupt):   # Ctrl+D or Ctrl+C
            self.say("\nCancelled.")
            return None
        if not password:
            self.say("The password can't be empty.")
            return None
        if password != again:
            self.say("The passwords don't match. Nothing changed.")
            return None
        return password

    def change_users(self, query: str, params: list[str], done: str) -> None:
        # The password is sent as a separate value (%s), so it never appears in the query text
        if self.run_in_transaction(query, params):
            self.say_done(done)

    # ---- Patients

    def do_addpatient(self, arg: str) -> None:
        """Add a patient (admin and medical_user). Their personal data is stored encrypted."""
        allowed = self.conn.execute(
            "SELECT has_table_privilege('public.patient', 'INSERT') AND has_table_privilege('public.patient', 'SELECT')"
            " AND has_table_privilege('public.patient_identity', 'INSERT')"
        ).fetchone()[0]
        if not allowed:   # PostgreSQL would refuse the INSERT anyway: this just saves typing everything first
            self.say("Only admins and medical users can add patients.")
            return
        key = os.environ.get("TDM_DATA_KEY", "")
        if len(key) < 16:
            self.say(KEY_MISSING)
            return

        patient = self.ask_patient()
        if patient:
            # The key and the personal data are sent as separate values, never inside the query text
            cursor = self.run_in_transaction(ADD_PATIENT, {**patient, "key": key})
            if cursor:
                self.say_done(f"Added patient {cursor.fetchone()[0]}. Their personal data is stored encrypted.")

    def ask_patient(self) -> dict | None:
        """Ask for the patient's details. Gives them, or None if something is wrong."""
        if readline:
            readline.set_auto_history(False)   # keep the answers out of the Up-arrow history
        try:
            sex = input("Sex (F, M or U): ").strip().upper()
            name = input("Name: ").strip()
            address = input("Address (Enter to skip): ").strip()
            birth_date = input("Date of birth, YYYY-MM-DD (Enter to skip): ").strip()
            hospital_no = input("Hospital number (Enter to skip): ").strip()
        except (EOFError, KeyboardInterrupt):   # Ctrl+D or Ctrl+C
            self.say("\nCancelled.")
            return None
        finally:
            if readline:
                readline.set_auto_history(True)

        if sex not in ("F", "M", "U"):
            self.say("Sex must be F, M or U. Nothing was saved.")
            return None
        if not name:
            self.say("The name can't be empty. Nothing was saved.")
            return None
        if birth_date:
            try:
                born = date.fromisoformat(birth_date)
            except ValueError:
                self.say("Write the date of birth as YYYY-MM-DD, e.g. 2012-03-04. Nothing was saved.")
                return None
            if born > date.today():
                self.say("The date of birth is in the future. Nothing was saved.")
                return None
            birth_date = born.isoformat()
        return {
            "sex": sex,
            "name": name,
            "address": address or None,   # skipped fields stay empty (NULL)
            "birth_date": birth_date or None,
            "hospital_no": hospital_no or None,
        }

    # ---- Recordings (.edf). Each one changes the database and the patient's parquet file on Hugging Face
    #      in one transaction: first the database, then Hugging Face, then the commit (see all_or_nothing).

    def do_addrecording(self, arg: str) -> None:
        """Add an .edf recording to a patient (admin, medical_user): its details and seizures go to the
        database, its signal to the patient's parquet file. Usage: addrecording <patient id> <file.edf>"""
        parsed = _id_and_file(arg)
        if not parsed or parsed[1].suffix.lower() != ".edf":
            self.say("Usage: addrecording <patient id> <file.edf>")
            return
        patient_id, edf = parsed
        if self.transaction_open() or not self.may(
            "SELECT has_table_privilege('public.recording', 'INSERT')"
            " AND has_table_privilege('public.seizure_annotation', 'INSERT')"
            " AND has_table_privilege('public.patient', 'UPDATE')",
            "Only admins and medical users can add recordings.",
        ):
            return
        if not edf.is_file():
            self.say(f"There is no file {edf}.")
            return
        try:
            info = edf_info(edf)
        except OSError:
            self.say(f"Can't read {edf}: it isn't a valid .edf file.")
            return
        try:
            seizures = seizures_in(edf)
        except (OSError, ValueError, IndexError):   # a summary file that can't be read or is cut short
            self.say(f"Can't read the seizures of {edf.name} from the summary file next to it.")
            return
        hub = self.open_hub(write=True)
        if hub is None:
            return
        age = self.ask_age()
        if age is None:
            return
        recording = {**info, "patient_id": patient_id, "source_uri": edf.name, "sha256": sha256_of(edf), "age_years": age}
        path = hub.raw_path(patient_id)

        with tempfile.TemporaryDirectory() as tmp:
            def steps(undo: list) -> int:
                self.lock_patient(patient_id)
                recording_id = self.conn.execute(ADD_RECORDING, recording).fetchone()[0]
                with self.conn.cursor() as cursor:
                    cursor.executemany(
                        "INSERT INTO public.seizure_annotation (recording_id, start_s, end_s) VALUES (%s, %s, %s)",
                        [(recording_id, start, end) for start, end in seizures or []],
                    )
                self.conn.execute("UPDATE public.patient SET raw_file_path = %s WHERE patient_id = %s", [path, patient_id])
                self.conn.execute(CHECK_NOW)

                old = hub.download(path, Path(tmp))   # None if the patient has no file yet
                new = Path(tmp) / "new.parquet"
                if old:
                    shutil.copyfile(old, new)
                add_to_parquet(edf, new, patient_id, recording_id, info["sample_rate_hz"])
                undo.append(lambda: hub.restore(path, old))
                hub.upload(new, path)
                return recording_id

            recording_id = self.all_or_nothing(steps, begin=self.begin_sql("read committed"))

        if recording_id:
            found = "no seizure list found next to the file" if seizures is None else f"{len(seizures)} seizure(s)"
            self.say(f"Added recording {recording_id} to patient {patient_id} ({found}).")

    def do_removerecording(self, arg: str) -> None:
        """Remove a recording (admin, medical_user): its details and seizures from the database, its signal
        from the patient's parquet file. Usage: removerecording <recording id>"""
        words = _words(arg)
        if len(words) != 1 or not words[0].isdecimal():
            self.say("Usage: removerecording <recording id>")
            return
        recording_id = int(words[0])
        if self.transaction_open() or not self.may(
            "SELECT has_table_privilege('public.recording', 'DELETE') AND has_table_privilege('public.patient', 'UPDATE')",
            "Only admins and medical users can remove recordings.",
        ):
            return
        hub = self.open_hub(write=True)
        if hub is None:
            return

        with tempfile.TemporaryDirectory() as tmp:
            def steps(undo: list) -> int:
                row = self.conn.execute("SELECT patient_id FROM public.recording WHERE recording_id = %s", [recording_id]).fetchone()
                if row:
                    self.lock_patient(row[0])
                # ON DELETE CASCADE removes the recording's seizures too
                if not row or not self.conn.execute(
                    "DELETE FROM public.recording WHERE recording_id = %s RETURNING 1", [recording_id]
                ).fetchone():
                    raise Refused(f"There is no recording {recording_id}.")
                patient_id, path = row[0], hub.raw_path(row[0])
                old = hub.download(path, Path(tmp))
                new = Path(tmp) / "new.parquet"
                removed, left = remove_from_parquet(old, new, patient_id, recording_id) if old else (0, 0)
                if not removed:
                    raise Refused(f"The signal of recording {recording_id} isn't in {path} on Hugging Face.")
                if not left:   # nothing else in the file: it is deleted
                    self.conn.execute("UPDATE public.patient SET raw_file_path = NULL WHERE patient_id = %s", [patient_id])
                self.conn.execute(CHECK_NOW)

                undo.append(lambda: hub.restore(path, old))
                if left:
                    hub.upload(new, path)
                else:
                    hub.delete(path)
                return patient_id

            patient_id = self.all_or_nothing(steps, begin=self.begin_sql("read committed"))

        if patient_id:
            self.say(f"Removed recording {recording_id} of patient {patient_id}.")

    def ask_age(self) -> int | None:
        try:
            answer = input("Patient's age at this recording, in years: ").strip()
        except (EOFError, KeyboardInterrupt):   # Ctrl+D or Ctrl+C
            self.say("\nCancelled.")
            return None
        if not answer.isdecimal() or int(answer) > 120:
            self.say("The age must be a whole number from 0 to 120. Nothing was saved.")
            return None
        return int(answer)

    def lock_patient(self, patient_id: int) -> None:
        """Lock the patient's row until the transaction ends. Two changes to the same patient (who has one
        parquet file) can't run at the same time: the second one waits for the first."""
        if not self.conn.execute("SELECT 1 FROM public.patient WHERE patient_id = %s FOR UPDATE", [patient_id]).fetchone():
            raise Refused(f"There is no patient {patient_id}.")

    # ---- Processed files (.npy): only on Hugging Face, the database doesn't change

    def do_addnpy(self, arg: str) -> None:
        """Upload a patient's processed .npy file, replacing the old one (admin, developer).
        Usage: addnpy <patient id> <file.npy>"""
        parsed = _id_and_file(arg)
        if not parsed or parsed[1].suffix.lower() != ".npy":
            self.say("Usage: addnpy <patient id> <file.npy>")
            return
        patient_id, npy = parsed
        if not self.may_change_npy(patient_id):
            return
        try:
            np.load(npy, mmap_mode="r")   # reads only the header: is it really a .npy file?
        except (OSError, ValueError) as problem:
            self.say(f"Can't read {npy}: {_first_line(problem)}")
            return
        hub = self.open_hub(write=True)
        if hub and self.try_step(lambda: hub.upload(npy, hub.npy_path(patient_id))):
            self.say(f"Uploaded {npy.name} as {hub.npy_path(patient_id)}.")

    def do_removenpy(self, arg: str) -> None:
        """Delete a patient's processed .npy file (admin, developer). Usage: removenpy <patient id>"""
        words = _words(arg)
        if len(words) != 1 or not words[0].isdecimal():
            self.say("Usage: removenpy <patient id>")
            return
        patient_id = int(words[0])
        if not self.may_change_npy(patient_id):
            return
        hub = self.open_hub(write=True)
        if hub and self.try_step(lambda: hub.delete(hub.npy_path(patient_id))):
            self.say(f"Deleted {hub.npy_path(patient_id)}.")

    def may_change_npy(self, patient_id: int) -> bool:
        # Hugging Face only checks the token, so the CLI asks PostgreSQL which group the user is in
        if not self.may(
            "SELECT pg_has_role('admin', 'USAGE') OR pg_has_role('developer', 'USAGE')",
            "Only admins and developers can add or remove .npy files.",
        ):
            return False
        if not self.conn.execute("SELECT 1 FROM public.patient WHERE patient_id = %s", [patient_id]).fetchone():
            self.say(f"There is no patient {patient_id}.")
            return False
        return True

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
        if self.transaction_open():
            return
        private = self.conn.execute("SELECT has_table_privilege('public.patient_identity', 'SELECT')").fetchone()[0]
        key = os.environ.get("TDM_DATA_KEY", "")
        if private and len(key) < 16:
            self.say(KEY_MISSING)
            return
        hub = self.open_hub()
        if hub is None:
            return

        def read_tables(undo: list) -> dict[str, pl.DataFrame]:
            patients = self.conn.execute(PATIENTS_WITH_PERSONAL_DATA, {"key": key}) if private else self.conn.execute(PATIENTS)
            return {
                "patients": to_table(patients),
                "recordings": to_table(self.conn.execute(RECORDINGS if private else RECORDINGS_CLINICAL)),
                "seizures": to_table(self.conn.execute("SELECT * FROM public.seizure_annotation ORDER BY seizure_id")),
            }

        # One read-only snapshot: the tables as they all were at the same moment, even if others change them meanwhile
        tables = self.all_or_nothing(read_tables, begin="BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if tables is None:
            return

        def save_all() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            for name, table in tables.items():
                table.write_parquet(folder / f"{name}.parquet")
            hub.download_signals(folder)

        if self.try_step(save_all):
            personal = "with" if private else "without"
            self.say(f"Downloaded to {folder} ({personal} personal data). Keep it on this computer, never upload it.")

    # ---- Helpers for the commands above

    def may(self, check: str, refusal: str) -> bool:
        """Ask PostgreSQL whether the user may do this, before asking them anything. (PostgreSQL would
        refuse the change itself anyway: this only saves typing for nothing.)"""
        if self.conn.execute(check).fetchone()[0]:
            return True
        self.say(refusal)
        return False

    def transaction_open(self) -> bool:
        if self.in_transaction():
            self.say("Commit or rollback your transaction first: this command runs as its own transaction.")
        return self.in_transaction()

    def open_hub(self, write: bool = False) -> Hub | None:
        try:
            return Hub(write)
        except HubError as problem:
            self.say(str(problem))
        except (OSError, KeyError) as problem:   # configs/connections.yaml missing or incomplete
            self.say(f"Can't read the Hugging Face settings in configs/connections.yaml: {_first_line(problem)}")
        return None

    def all_or_nothing(self, steps: Callable, begin: str | None = None):
        """Run steps(undo) in a new transaction and commit it only if every step works.

        A file change on Hugging Face can't be rolled back, so steps do it last, after every database
        check, and first add to undo a function that puts the file back as it was. If a step fails, the
        file is put back (while the patient is still locked) and the transaction is rolled back.
        Gives what steps gave, or None if it failed."""
        undo: list[Callable] = []
        self.conn.execute(begin or self.begin_sql())
        try:
            result = steps(undo)
        except (Exception, KeyboardInterrupt) as problem:  # noqa: BLE001 (any failure: database, file or network; Ctrl+C)
            if undo and not self.still_connected():   # the lock is gone: putting the file back could undo someone else's work
                self.explain(problem)
                self.say(LOCK_GONE)
                return None
            not_put_back = self.put_back(undo)   # first, while the lock still keeps others waiting
            if self.connected() and self.in_transaction():
                self.conn.execute("ROLLBACK")
            self.explain(problem)
            if not_put_back:
                self.say(f"Error: couldn't put the file on Hugging Face back as it was: {not_put_back}")
                self.say("Rolled back in the database, but put the file back by hand (Hugging Face keeps its history).")
            else:
                self.say(("The file on Hugging Face was put back as it was.\n" if undo else "") + "Rolled back: nothing was saved.")
            return None

        try:
            self.conn.execute("COMMIT")
            return result
        except (psycopg.Error, KeyboardInterrupt) as problem:   # in practice: the connection broke
            self.explain(problem)
            if undo:   # the lock ended with the transaction, so putting the file back could undo someone else's work
                self.say(LOCK_GONE)
            return None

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
                return _first_line(problem)
        return None

    def try_step(self, step: Callable) -> bool:
        """Run a step outside the database (files, Hugging Face). Explains the problem if it fails."""
        try:
            step()
            return True
        except (Exception, KeyboardInterrupt) as problem:  # noqa: BLE001 (any failure: file or network; Ctrl+C)
            self.explain(problem)
            return False

    def explain(self, problem: BaseException) -> None:
        if isinstance(problem, psycopg.Error):
            self.report(problem)
        elif isinstance(problem, KeyboardInterrupt):
            self.say("Cancelled.")
        else:
            self.say(f"Error: {_first_line(problem)}")

    def do_whoami(self, arg: str) -> None:
        """Show who you are logged in as, your project role, and which database you are on."""
        user = self.conn.execute("SELECT current_user").fetchone()[0]
        self.say(f"{user} ({project_role(self.conn)}) on {self.conn.info.host}/{self.conn.info.dbname}")

    def do_exit(self, arg: str) -> bool:
        """Leave tdm. A transaction that is still open is rolled back."""
        if self.in_transaction() and self.connected():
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


def _first_line(problem: BaseException) -> str:
    return (str(problem).strip().splitlines() or [type(problem).__name__])[0]

