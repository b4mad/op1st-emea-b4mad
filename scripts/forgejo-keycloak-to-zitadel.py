#!/usr/bin/env python3
"""Move Forgejo users from the Keycloak login source to Zitadel, with no action needed from them.

Forgejo login source 1 (`b4mad`) is Keycloak realm `b4mad-forgejo`, which is a
Codeberg login bridge. Source 2 (`b4mad-id`) is Zitadel, whose org `git` has a
Codeberg IdP. Both store the same numeric Codeberg user ID, so for each Forgejo
user created through source 1 with no Zitadel link yet:

  1. read their Codeberg ID and username from Keycloak,
  2. find or create the matching Zitadel human in org `git`, linked to Codeberg
     (Zitadel API, admin PAT from Secret b4mad-zitadel/iam-admin-pat),
  3. insert a Forgejo external_login_user row for source 2 pointing at that
     Zitadel user ID.

Their next Codeberg login via `b4mad-id` then opens their existing Forgejo account.

Dry run by default. Re-running is safe: it skips existing Zitadel users and
existing Forgejo links. Take a CNPG backup of the Forgejo DB before --apply.

  scripts/forgejo-keycloak-to-zitadel.py                  # plan only
  scripts/forgejo-keycloak-to-zitadel.py --only chris420  # plan for one user
  scripts/forgejo-keycloak-to-zitadel.py --only chris420 --apply

Bead: op1st-emea-b4mad-6b8
"""

import argparse
import base64
import json
import subprocess
import sys
import urllib.error
import urllib.request

ZITADEL_API = "https://id-admin.apps.nostromo.erdgeschoss.b4mad.emea.operate-first.cloud"
ZITADEL_ORG = "git"
ZITADEL_IDP = "Codeberg"
KC_REALM = "b4mad-forgejo"
KC_IDP = "codeberg"
FORGEJO_SRC_KEYCLOAK = 1
FORGEJO_SRC_ZITADEL = 2
FORGEJO_SRC_ZITADEL_NAME = "b4mad-id"
SEP = "\x1f"


def oc(*args: str) -> str:
    p = subprocess.run(["oc", *args], capture_output=True, text=True)
    if p.returncode:
        # Never include the command line: it carries PGPASSWORD.
        raise RuntimeError(f"oc {args[0]} {args[1] if len(args) > 1 else ''}...: {p.stderr.strip()[:300]}")
    return p.stdout


def secret(ns: str, name: str, key: str) -> str:
    raw = oc("-n", ns, "get", "secret", name, "-o", f"jsonpath={{.data.{key}}}")
    return base64.b64decode(raw).decode()


class DB:
    """psql inside a CNPG pod, logging in with the app Secret over localhost."""

    def __init__(self, ns: str, pod: str, sec: str, user_key: str, db: str | None = None):
        self.ns, self.pod = ns, pod
        self.user = secret(ns, sec, user_key)
        self.password = secret(ns, sec, "password")
        self.db = db or secret(ns, sec, "dbname")

    def rows(self, sql: str) -> list[list[str]]:
        out = oc(
            "-n", self.ns, "exec", self.pod, "-c", "postgres", "--",
            "env", f"PGPASSWORD={self.password}",
            "psql", "-h", "localhost", "-U", self.user, "-d", self.db,
            "-v", "ON_ERROR_STOP=1", "-At", "-F", SEP, "-c", sql,
        )
        return [line.split(SEP) for line in out.splitlines() if line]


def q(value: str | None) -> str:
    """SQL string literal."""
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def in_list(values) -> str:
    return "(" + ",".join(q(v) for v in values) + ")"


class Zitadel:
    def __init__(self):
        # The stored PAT ends in a newline, which is invalid in a header.
        self.auth = "Bearer " + secret("b4mad-zitadel", "iam-admin-pat", "pat").strip()

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            ZITADEL_API + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": self.auth, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: HTTP {e.code}: {e.read().decode()[:300]}") from None

    def add_human(self, org_id: str, idp_id: str, u: dict) -> str:
        body = {
            "organization": {"orgId": org_id},
            "username": u["email"],
            "profile": {
                "givenName": u["first_name"] or u["codeberg_name"],
                "familyName": u["last_name"] or u["codeberg_name"],
                "displayName": u["full_name"] or u["codeberg_name"],
            },
            # Codeberg verified it, and Keycloak recorded it as verified.
            "email": {"email": u["email"], "isVerified": True},
            "idpLinks": [{"idpId": idp_id, "userId": u["codeberg_id"], "userName": u["codeberg_name"]}],
        }
        return self.call("POST", "/v2/users/human", body)["userId"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="make the changes (default: plan only)")
    ap.add_argument("--only", help="comma-separated Forgejo usernames to limit the run to")
    args = ap.parse_args()
    only = {n.strip().lower() for n in args.only.split(",")} if args.only else None

    forgejo = DB("b4mad-forgejo", "prod-1", "prod-app", "username")
    # The Keycloak app Secret names database `app`; the real one is `keycloak`.
    keycloak = DB("b4mad-keycloak", "postgresql-1", "postgresql-app", "user", db="keycloak")
    zdb = DB("b4mad-zitadel", "prod-1", "prod-app", "username")

    # 1. Forgejo users from the Keycloak source with no Zitadel link (source 2 or 3).
    fj = forgejo.rows(f"""
        select u.id, u.lower_name, u.email, u.full_name from "user" u
        where u.type = 0 and u.login_source = {FORGEJO_SRC_KEYCLOAK}
          and not exists (select 1 from external_login_user e join login_source ls on ls.id = e.login_source_id
                          where e.user_id = u.id and ls.cfg::json->>'OpenIDConnectAutoDiscoveryURL' like '%id.b4mad.industries%')
        order by u.lower_name;""")
    users = {r[1]: {"forgejo_id": r[0], "name": r[1], "email": r[2], "full_name": r[3]} for r in fj}
    if only:
        missing = only - users.keys()
        if missing:
            print(f"not candidates (unknown, or already linked): {', '.join(sorted(missing))}", file=sys.stderr)
        users = {k: v for k, v in users.items() if k in only}
    if not users:
        print("nothing to do")
        return 0

    # 2. Their Codeberg identity in Keycloak.
    kc = keycloak.rows(f"""
        select u.username, fi.federated_user_id, fi.federated_username, u.email, u.first_name, u.last_name
        from user_entity u join realm r on r.id = u.realm_id
        join federated_identity fi on fi.user_id = u.id and fi.identity_provider = {q(KC_IDP)}
        where r.name = {q(KC_REALM)} and u.username in {in_list(users)};""")
    for name, cb_id, cb_name, kc_email, first, last in kc:
        users[name].update(codeberg_id=cb_id, codeberg_name=cb_name, kc_email=kc_email,
                           first_name=first, last_name=last)

    # 3. Zitadel: org, IdP, existing Codeberg links and usernames.
    org_id, instance_id = zdb.rows(f"select id, instance_id from projections.orgs1 where name = {q(ZITADEL_ORG)};")[0]
    idp_id = zdb.rows(f"""select id from projections.idp_templates6
        where name = {q(ZITADEL_IDP)} and resource_owner = {q(org_id)} and instance_id = {q(instance_id)};""")[0][0]
    cb_ids = [u["codeberg_id"] for u in users.values() if "codeberg_id" in u]
    linked = dict(zdb.rows(f"""select external_user_id, user_id from projections.idp_user_links3
        where idp_id = {q(idp_id)} and instance_id = {q(instance_id)} and external_user_id in {in_list(cb_ids or [''])};"""))
    taken = dict(zdb.rows(f"""select lower(username), id from projections.users14
        where resource_owner = {q(org_id)} and instance_id = {q(instance_id)}
          and lower(username) in {in_list([(u['email'] or '').lower() for u in users.values()])};"""))

    zitadel = Zitadel() if args.apply else None
    failed = 0
    print(f"{'forgejo user':<18} {'codeberg':<18} {'action':<22} detail")
    for u in users.values():
        n = u["name"]
        if "codeberg_id" not in u:
            print(f"{n:<18} {'-':<18} {'SKIP':<22} no Codeberg identity in Keycloak (manual)")
            continue
        if u["email"].lower() != (u["kc_email"] or "").lower():
            note = f" (Forgejo email differs from Keycloak: {u['kc_email']})"
        else:
            note = ""

        zid = linked.get(u["codeberg_id"])
        if zid:
            action = "link existing"
        elif u["email"].lower() in taken:
            print(f"{n:<18} {u['codeberg_name']:<18} {'SKIP':<22} Zitadel username {u['email']} exists "
                  f"without this Codeberg link (manual)")
            continue
        else:
            action = "create + link"

        if not args.apply:
            print(f"{n:<18} {u['codeberg_name']:<18} {action:<22} {u['email']}{note}")
            continue
        try:
            if not zid:
                zid = zitadel.add_human(org_id, idp_id, u)
            forgejo.rows(f"""
                insert into external_login_user (external_id, user_id, login_source_id, provider, email, name, nick_name)
                values ({q(zid)}, {u['forgejo_id']}, {FORGEJO_SRC_ZITADEL}, {q(FORGEJO_SRC_ZITADEL_NAME)},
                        {q(u['email'])}, {q(u['full_name'] or n)}, {q(u['email'])})
                on conflict (external_id, login_source_id) do nothing;""")
            print(f"{n:<18} {u['codeberg_name']:<18} {'DONE ' + action:<22} zitadel {zid}{note}")
        except (RuntimeError, urllib.error.URLError) as e:
            # Only these: their messages hold no secrets (an http.client header
            # error would echo the PAT). Anything else aborts with a traceback.
            failed += 1
            print(f"{n:<18} {u['codeberg_name']:<18} {'FAILED':<22} {str(e)[:300]}")

    if not args.apply:
        print("\nplan only; re-run with --apply")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
