"""Entry point: run with `tdm` or `python -m tdm`."""

import getpass
import sys

from dotenv import load_dotenv

from tdm import __version__
from tdm.db import LoginError, host_of, login, project_role, server_address
from tdm.shell import Shell


def main() -> int:
    load_dotenv()   # puts DATABASE_URL from .env into the environment
    if sys.argv[1:] == ["ui"]:
        try:
            from tdm.ui.app import TrainingDataApp
        except ModuleNotFoundError as error:
            if error.name != "textual":
                raise
            print("Install the interface dependencies with pip install -r requirements.txt")
            return 1
        TrainingDataApp().run()
        return 0

    print(f"tdm {__version__}")

    try:
        address = server_address()
        user = input("User: ").strip()
        password = getpass.getpass("Password: ")
        print(f"Connecting to {host_of(address)}...")
        conn = login(address, user, password)
    except LoginError as error:
        print(error)
        return 1
    except (KeyboardInterrupt, EOFError):   # Ctrl+C or Ctrl+D while logging in
        print()
        return 1

    with conn:
        print(f"Logged in as {user} ({project_role(conn)}). Type help to see the commands.")
        Shell(conn).run()

    return 0


if __name__ == "__main__":
    sys.exit(main())
