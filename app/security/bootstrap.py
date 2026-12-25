"""Create the initial organization administrator without exposing a web signup."""
import argparse
from getpass import getpass
from dotenv import load_dotenv
from pydantic import TypeAdapter, EmailStr
from app.graph.access_repository import AccessRepository


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    email = str(TypeAdapter(EmailStr).validate_python(args.email))
    password = getpass("Administrator password (12+ characters): ")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match")
    load_dotenv()
    repository = AccessRepository()
    try:
        repository.bootstrap(args.organization, email, password)
    finally:
        repository.close()
    print("Organization and administrator created. Sign in at /ui/login.html")


if __name__ == "__main__":
    main()
