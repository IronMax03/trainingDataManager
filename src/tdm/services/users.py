"""User roles and account operations. PostgreSQL enforces the grants."""

import psycopg

from tdm.db import PROJECT_ROLES
from tdm.services.session import Problem, Session


def listing(session: Session) -> psycopg.Cursor:
    return session.conn.execute(
        'SELECT u.rolname AS name, g.rolname AS "group" FROM pg_roles u'
        " JOIN pg_auth_members m ON m.member = u.oid"
        " JOIN pg_roles g ON g.oid = m.roleid"
        " WHERE u.rolcanlogin AND NOT u.rolsuper AND NOT u.rolcreaterole"
        " AND g.rolname = ANY(%s) ORDER BY g.rolname, u.rolname",
        [PROJECT_ROLES],
    )


def create(session: Session, name: str, group: str, password: str, repeat: str) -> str:
    if not password:
        raise Problem("The password can't be empty.")
    if password != repeat:
        raise Problem("The passwords don't match. Nothing changed.")
    session.execute("SELECT public.create_user(%s, %s, %s)", [name, password, group])
    return f"Added {name} to {group}."


def remove(session: Session, name: str) -> str:
    session.execute("SELECT public.drop_user(%s)", [name])
    return f"Removed {name}."


def set_group(session: Session, name: str, group: str) -> str:
    session.execute("SELECT public.change_group(%s, %s)", [name, group])
    return f"{name} is now in {group}."
