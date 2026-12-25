"""Inventory legacy uploads or explicitly classify and reindex one selected file."""
import argparse
from pathlib import Path

from dotenv import load_dotenv

from app.security.access import principal, require, validate_visibility
from app.security.cli import signed_in

UPLOAD_ROOT = Path("data/uploads")
COLLECTIONS = {"policies":"document", "websites":"document", "employees":"employees", "templates":"template"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True, help="Organization administrator login")
    parser.add_argument("--path", type=Path, help="Exact existing upload to classify; omit to inventory")
    parser.add_argument("--visibility", choices=["personal","department","organization"])
    parser.add_argument("--department-id")
    parser.add_argument("--owner-email", help="Explicit owner of the selected legacy upload")
    args = parser.parse_args()
    load_dotenv()
    with signed_in(args.email) as repository:
        require("manage_settings")
        if args.path is None:
            for collection in COLLECTIONS:
                for path in sorted((UPLOAD_ROOT / collection).glob("*--*")):
                    if path.is_file():
                        resource_id = path.stem.rsplit("--",1)[-1]
                        if not repository.resource(resource_id):
                            print(f"UNCLASSIFIED {resource_id} {path}")
            return
        if not args.visibility or not args.owner_email:
            parser.error("Classifying a file requires --visibility and --owner-email")
        path = args.path.resolve(strict=True)
        collection = path.parent.name
        if collection not in COLLECTIONS or path.parent.parent != UPLOAD_ROOT.resolve() or "--" not in path.stem:
            parser.error("Select a file directly under data/uploads/policies, websites, employees, or templates")
        resource_id = path.stem.rsplit("--",1)[-1]
        if not resource_id.isalnum() or repository.resource(resource_id):
            parser.error("File already has access metadata, or its upload ID is invalid")
        validate_visibility(args.visibility, args.department_id)
        owners = repository.rows("MATCH (u:AppUser {email:$email,org_id:$org,active:true}) RETURN u.id AS id", email=args.owner_email.strip().casefold(), org=principal().org_id)
        if not owners:
            parser.error("Choose an active owner in your organization")
        owner = repository.user_principal(owners[0]["id"])
        repository.register_resource(owner, resource_id, path=str(path), kind=COLLECTIONS[collection], visibility=args.visibility, department_id=args.department_id)
        try:
            if collection in {"policies", "websites"}:
                from app.api.ingestion_service import ingestion
                ingestion.policy(path, path.name)
            elif collection == "employees":
                from app.api.ingestion_service import ingestion
                ingestion.employees(path)
            # Existing templates retain their SQLite IDs and resolve the ACL by stored path.
        except Exception:
            repository.retire_resource(resource_id, principal().org_id)
            raise
        print(f"Classified {path} as {args.visibility} for {owner.email}")


if __name__ == "__main__":
    main()
