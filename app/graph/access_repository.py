"""Organization identity, role grants, sessions, and document ACLs in Neo4j."""

import hashlib
import os
import secrets
from time import time
from uuid import uuid4

from fastapi import HTTPException
from neo4j import GraphDatabase

from app.security.access import CAPABILITIES, Principal
from app.security.passwords import hash_password, verify_password


class AccessRepository:
    def __init__(self, driver=None) -> None:
        self.driver = driver or GraphDatabase.driver(
            os.environ["NEO4J_URI"],
            auth=(os.environ["NEO4J_USERNAME"], os.environ["NEO4J_PASSWORD"]),
        )
        with self.driver.session() as session:
            for label in (
                "Organization",
                "AppUser",
                "AccessRole",
                "Department",
                "AccessResource",
                "LoginSession",
                "LoginThrottle",
            ):
                session.run(
                    f"CREATE CONSTRAINT access_{label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE"
                ).consume()
            session.run(
                "CREATE CONSTRAINT app_user_email IF NOT EXISTS FOR (n:AppUser) REQUIRE n.email IS UNIQUE"
            ).consume()
            session.run(
                "CREATE CONSTRAINT access_department_name IF NOT EXISTS FOR (n:Department) REQUIRE (n.org_id, n.normalized_name) IS UNIQUE"
            ).consume()
            session.run(
                "CREATE CONSTRAINT access_role_name IF NOT EXISTS FOR (n:AccessRole) REQUIRE (n.org_id, n.normalized_name) IS UNIQUE"
            ).consume()

    def close(self) -> None:
        self.driver.close()

    def rows(self, query: str, **parameters) -> list[dict]:
        with self.driver.session() as session:
            return session.run(query, **parameters).data()

    def bootstrap(self, organization: str, email: str, password: str) -> None:
        password_hash = hash_password(password)

        def write(tx):
            # Lock the singleton bootstrap marker to prevent concurrent first admins.
            tx.run(
                "MERGE (o:Organization {id: 'default'}) ON CREATE SET o.name=$name, o.epoch=0 SET o.bootstrap_lock=coalesce(o.bootstrap_lock,0)+1 RETURN o",
                name=organization,
            ).single()
            if tx.run("MATCH (u:AppUser) RETURN count(u) AS count").single()["count"]:
                raise ValueError("Accounts already exist; use Settings to manage users")
            tx.run(
                "MATCH (o:Organization {id:'default'}) CREATE (u:AppUser {id:$id, org_id:o.id, email:$email, password_hash:$password_hash, active:true, admin:true}) CREATE (u)-[:MEMBER_OF]->(o)",
                id=uuid4().hex,
                email=email.strip().casefold(),
                password_hash=password_hash,
            ).consume()

        with self.driver.session() as session:
            session.execute_write(write)

    def login(self, email: str, password: str) -> tuple[str, str]:
        email = email.strip().casefold()
        now = time()
        throttle_id = hashlib.sha256(email.encode()).hexdigest()
        rows = self.rows(
            "MERGE (t:LoginThrottle {id:$id}) ON CREATE SET t.attempts=0,t.window=$now SET t.attempts=CASE WHEN t.window < $now-900 THEN 1 ELSE t.attempts+1 END, t.window=CASE WHEN t.window < $now-900 THEN $now ELSE t.window END RETURN t.attempts AS attempts",
            id=throttle_id,
            now=now,
        )
        # if rows[0]["attempts"] > 10:
        #     raise HTTPException(429, "Too many login attempts. Try again in 15 minutes")
        rows = self.rows(
            "MATCH (u:AppUser {email:$email,active:true}) RETURN u", email=email
        )
        print(rows)
        user = dict(rows[0]["u"]) if rows else None
        # Do equivalent password work for an unknown address.
        encoded = (
            user["password_hash"] if user else "scrypt$" + "00" * 16 + "$" + "00" * 64
        )
        valid = verify_password(password, encoded)
        if not user or not valid:
            raise HTTPException(401, "Invalid email or password")
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.rows(
            "MATCH (u:AppUser {id:$user}) CREATE (s:LoginSession {id:$id,csrf:$csrf,expires:$expires}) CREATE (s)-[:AUTHENTICATES]->(u)",
            user=user["id"],
            id=self.token_hash(token),
            csrf=csrf,
            expires=now + 28800,
        )
        self.rows("MATCH (t:LoginThrottle {id:$id}) DELETE t", id=throttle_id)
        return token, csrf

    @staticmethod
    def token_hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def authenticate(self, token: str) -> tuple[Principal, str] | None:
        rows = self.rows(
            "MATCH (s:LoginSession {id:$id})-[:AUTHENTICATES]->(u:AppUser {active:true}) WHERE s.expires > $now RETURN u.id AS user_id, s.csrf AS csrf",
            id=self.token_hash(token),
            now=time(),
        )
        if not rows:
            return None
        user = self.user_principal(rows[0]["user_id"])
        return (user, rows[0]["csrf"]) if user else None

    def user_principal(self, user_id: str) -> Principal | None:
        rows = self.rows(
            """MATCH (u:AppUser {id:$id, active:true})-[:MEMBER_OF]->(o:Organization)
            OPTIONAL MATCH (u)-[:ASSIGNED_ROLE]->(r:AccessRole {org_id:o.id})
            OPTIONAL MATCH (r)-[:CAN_READ]->(d:Department {org_id:o.id})
            RETURN u, o.epoch AS epoch, collect(DISTINCT r.capabilities) AS grants,
                   collect(DISTINCT d.id) AS departments""",
            id=user_id,
        )
        if not rows:
            return None
        row = rows[0]
        user = dict(row["u"])
        departments = set(row["departments"])
        if user.get("department_id"):
            departments.add(user["department_id"])
        return Principal(
            user["id"],
            user["org_id"],
            user["email"],
            user.get("department_id"),
            tuple(sorted(departments)),
            frozenset(cap for grants in row["grants"] for cap in grants),
            bool(user.get("admin")),
            int(row["epoch"] or 0),
        )

    def logout(self, token: str) -> None:
        self.rows(
            "MATCH (s:LoginSession {id:$id}) DETACH DELETE s", id=self.token_hash(token)
        )

    def department_exists(self, org_id: str, department_id: str) -> bool:
        return bool(
            self.rows(
                "MATCH (d:Department {id:$id,org_id:$org}) RETURN d.id",
                id=department_id,
                org=org_id,
            )
        )

    def departments(self, org_id: str) -> list[dict]:
        return self.rows(
            "MATCH (d:Department {org_id:$org}) RETURN d.id AS id,d.name AS name ORDER BY name",
            org=org_id,
        )

    def settings(self, org_id: str) -> dict:
        return {
            "departments": self.departments(org_id),
            "roles": self.rows(
                "MATCH (r:AccessRole {org_id:$org}) OPTIONAL MATCH (r)-[:CAN_READ]->(d:Department) RETURN r.id AS id,r.name AS name,r.capabilities AS capabilities,collect(d.id) AS department_ids ORDER BY name",
                org=org_id,
            ),
            "users": self.rows(
                "MATCH (u:AppUser {org_id:$org}) OPTIONAL MATCH (u)-[:ASSIGNED_ROLE]->(r:AccessRole) RETURN u.id AS id,u.email AS email,u.department_id AS department_id,u.active AS active,u.admin AS admin,collect(r.id) AS role_ids ORDER BY email",
                org=org_id,
            ),
            "capabilities": sorted(CAPABILITIES),
        }

    def save_setting(self, kind: str, org_id: str, item: dict, actor_id: str) -> str:
        item_id = item.get("id") or uuid4().hex
        password = item.pop("password", None)
        password_hash = hash_password(password) if password else None
        if set(item.get("capabilities", [])) - CAPABILITIES:
            raise HTTPException(422, "Unknown capability")

        def write(tx):
            tx.run(
                "MATCH (o:Organization {id:$org}) SET o.epoch=coalesce(o.epoch,0)+1",
                org=org_id,
            ).consume()
            label = {
                "departments": "Department",
                "roles": "AccessRole",
                "users": "AppUser",
            }[kind]
            existing = tx.run(
                f"MATCH (n:{label} {{id:$id}}) RETURN n", id=item_id
            ).single()
            if existing and existing["n"].get("org_id") != org_id:
                raise HTTPException(404, "Setting not found")
            for ref_label, refs in (
                (
                    "Department",
                    item.get("department_ids", [])
                    + ([item["department_id"]] if item.get("department_id") else []),
                ),
                ("AccessRole", item.get("role_ids", [])),
            ):
                count = tx.run(
                    f"MATCH (n:{ref_label}) WHERE n.org_id=$org AND n.id IN $ids RETURN count(n) AS count",
                    org=org_id,
                    ids=list(set(refs)),
                ).single()["count"]
                if count != len(set(refs)):
                    raise HTTPException(
                        422,
                        "All departments and roles must belong to this organization",
                    )
            if kind == "users":
                if item_id == actor_id and (
                    not item.get("admin") or not item.get("active")
                ):
                    raise HTTPException(
                        409,
                        "You cannot disable or demote your own administrator account",
                    )
                if not existing and not password_hash:
                    raise HTTPException(422, "A password is required for new users")
                tx.run(
                    "MERGE (u:AppUser {id:$id}) SET u.org_id=$org,u.email=$email,u.department_id=$department,u.admin=$admin,u.active=$active WITH u MATCH (o:Organization {id:$org}) MERGE (u)-[:MEMBER_OF]->(o)",
                    id=item_id,
                    org=org_id,
                    email=item["email"].strip().casefold(),
                    department=item.get("department_id"),
                    admin=item.get("admin", False),
                    active=item.get("active", True),
                ).consume()
                tx.run(
                    "MATCH (u:AppUser {id:$id}) OPTIONAL MATCH (u)-[old:IN_DEPARTMENT]->() DELETE old",
                    id=item_id,
                ).consume()
                if item.get("department_id"):
                    tx.run(
                        "MATCH (u:AppUser {id:$id}),(d:Department {id:$department,org_id:$org}) MERGE (u)-[:IN_DEPARTMENT]->(d)",
                        id=item_id,
                        department=item["department_id"],
                        org=org_id,
                    ).consume()
                if password_hash:
                    tx.run(
                        "MATCH (u:AppUser {id:$id}) SET u.password_hash=$password WITH u OPTIONAL MATCH (s:LoginSession)-[:AUTHENTICATES]->(u) DETACH DELETE s",
                        id=item_id,
                        password=password_hash,
                    ).consume()
                tx.run(
                    "MATCH (u:AppUser {id:$id}) OPTIONAL MATCH (u)-[r:ASSIGNED_ROLE]->() DELETE r",
                    id=item_id,
                ).consume()
                tx.run(
                    "MATCH (u:AppUser {id:$id}) UNWIND $roles AS role MATCH (r:AccessRole {id:role,org_id:$org}) MERGE (u)-[:ASSIGNED_ROLE]->(r)",
                    id=item_id,
                    org=org_id,
                    roles=item.get("role_ids", []),
                ).consume()
            else:
                tx.run(
                    f"MERGE (n:{label} {{id:$id}}) SET n.org_id=$org,n.name=$name,n.normalized_name=$normalized",
                    id=item_id,
                    org=org_id,
                    name=item["name"].strip(),
                    normalized=item["name"].strip().casefold(),
                ).consume()
                tx.run(
                    f"MATCH (n:{label} {{id:$id}}),(o:Organization {{id:$org}}) MERGE (n)-[:BELONGS_TO]->(o)",
                    id=item_id,
                    org=org_id,
                ).consume()
                if kind == "roles":
                    tx.run(
                        "MATCH (r:AccessRole {id:$id}) SET r.capabilities=$capabilities WITH r OPTIONAL MATCH (r)-[g:CAN_READ]->() DELETE g",
                        id=item_id,
                        capabilities=item.get("capabilities", []),
                    ).consume()
                    tx.run(
                        "MATCH (r:AccessRole {id:$id}) UNWIND $departments AS department MATCH (d:Department {id:department,org_id:$org}) MERGE (r)-[:CAN_READ]->(d)",
                        id=item_id,
                        org=org_id,
                        departments=item.get("department_ids", []),
                    ).consume()

        with self.driver.session() as session:
            session.execute_write(write)
        return item_id

    def resource(self, resource_id: str) -> dict | None:
        rows = self.rows("MATCH (r:AccessResource {id:$id}) RETURN r", id=resource_id)
        return dict(rows[0]["r"]) if rows else None

    def register_resource(
        self,
        user: Principal,
        resource_id: str,
        *,
        path: str = "",
        kind: str = "document",
        visibility: str = "personal",
        department_id: str | None = None,
    ) -> None:
        self.rows(
            "CREATE (r:AccessResource {id:$id,org_id:$org,owner_id:$owner,kind:$kind,path:$path,visibility:$visibility,active:true}) SET r.department_id=$department WITH r MATCH (o:Organization {id:$org}),(u:AppUser {id:$owner}) CREATE (r)-[:BELONGS_TO]->(o) CREATE (u)-[:OWNS]->(r) WITH r OPTIONAL MATCH (d:Department {id:$department,org_id:$org}) FOREACH (_ IN CASE WHEN d IS NULL THEN [] ELSE [1] END | CREATE (r)-[:SHARED_WITH]->(d))",
            id=resource_id,
            org=user.org_id,
            owner=user.user_id,
            path=path,
            kind=kind,
            visibility=visibility,
            department=department_id,
        )

    def retire_resource(self, resource_id: str, org_id: str) -> None:
        self.rows(
            "MATCH (r:AccessResource {id:$id,org_id:$org}),(o:Organization {id:$org}) SET r.active=false,o.epoch=coalesce(o.epoch,0)+1",
            id=resource_id,
            org=org_id,
        )

    def update_resource_access(
        self,
        user: Principal,
        resource_id: str,
        visibility: str,
        department_id: str | None,
    ) -> None:
        def write(tx):
            # Lock before checking ownership; never reclassify somebody else's personal file.
            tx.run(
                "MATCH (o:Organization {id:$org}) SET o.epoch=coalesce(o.epoch,0)+1",
                org=user.org_id,
            ).consume()
            found = tx.run(
                "MATCH (r:AccessResource {id:$id,org_id:$org,active:true}) WHERE r.visibility <> 'personal' OR r.owner_id=$owner RETURN r",
                id=resource_id,
                org=user.org_id,
                owner=user.user_id,
            ).single()
            if not found:
                raise HTTPException(404, "Document not found")
            tx.run(
                "MATCH (r:AccessResource {id:$id}) SET r.visibility=$visibility,r.department_id=$department WITH r OPTIONAL MATCH (r)-[old:SHARED_WITH]->() DELETE old",
                id=resource_id,
                visibility=visibility,
                department=department_id,
            ).consume()
            if department_id:
                tx.run(
                    "MATCH (r:AccessResource {id:$id}),(d:Department {id:$department,org_id:$org}) MERGE (r)-[:SHARED_WITH]->(d)",
                    id=resource_id,
                    department=department_id,
                    org=user.org_id,
                ).consume()

        with self.driver.session() as session:
            session.execute_write(write)

    def employee_source_departments(self, org_id: str, resource_id: str) -> set[str]:
        rows = self.rows(
            "MATCH (e:Employee {org_id:$org,resource_id:$resource}) "
            "RETURN DISTINCT e.department_id AS department_id",
            org=org_id,
            resource=resource_id,
        )
        return {row["department_id"] for row in rows}
