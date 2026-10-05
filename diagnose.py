"""
Login 500 diagnostic.

The `/` endpoint works but `/api/login` returns 500. Those two differ in exactly
two ways: login touches the database, and login hashes a password. This checks
both and prints the real exception instead of a bare 500.

    python diagnose.py
"""

import traceback

FAIL = []


def section(name):
    print(f"\n{'─' * 62}\n  {name}\n{'─' * 62}")


# ── 1. environment ────────────────────────────────────────────────────────────
section("1. Environment")
try:
    import os
    from dotenv import load_dotenv
    load_dotenv()
    for k in ("DATABASE_URL", "SECRET_KEY", "ALGORITHM"):
        v = os.getenv(k)
        if not v:
            print(f"  MISSING  {k}")
            FAIL.append(f"{k} not set in .env")
        else:
            # show only the shape of the DSN, never the password
            if k == "DATABASE_URL":
                safe = v.split("@")[-1] if "@" in v else v
                print(f"  ok       {k}  → host: {safe[:70]}")
            else:
                print(f"  ok       {k}")
except Exception:
    traceback.print_exc()
    FAIL.append("could not load .env")


# ── 2. password hashing (passlib + bcrypt) ────────────────────────────────────
# Prime suspect: passlib 1.7.4 reads bcrypt.__about__, which bcrypt 4.1+ removed.
# That breaks pwd_context.verify() — and verify() is only called by /api/login,
# which is exactly the endpoint failing.
section("2. Password hashing")
try:
    import bcrypt
    print(f"  bcrypt version: {getattr(bcrypt, '__version__', 'unknown')}")
    print(f"  has __about__ : {hasattr(bcrypt, '__about__')}")
except Exception:
    traceback.print_exc()
    FAIL.append("bcrypt not importable")

try:
    from passlib.context import CryptContext
    import passlib
    print(f"  passlib version: {passlib.__version__}")
    ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
    h = ctx.hash("probe-password")
    ok = ctx.verify("probe-password", h)
    print(f"  hash+verify   : {'OK' if ok else 'VERIFY RETURNED FALSE'}")
    if not ok:
        FAIL.append("passlib verify returned False on a known-good hash")
except Exception as e:
    print("  HASHING IS BROKEN — this alone causes a 500 on /api/login:")
    traceback.print_exc()
    FAIL.append(f"passlib/bcrypt: {e}")


# ── 3. database ───────────────────────────────────────────────────────────────
section("3. Database")
try:
    from database import get_connection
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT 1")
    print("  connection     : OK")

    cur.execute("""SELECT table_name FROM information_schema.tables
                   WHERE table_schema='public' ORDER BY table_name""")
    tables = [r[0] for r in cur.fetchall()]
    print(f"  tables ({len(tables)})   : {', '.join(tables[:12])}{' …' if len(tables) > 12 else ''}")
    if "users" not in tables:
        FAIL.append("no `users` table — login cannot work")
        print("  MISSING `users` TABLE")
    else:
        cur.execute("SELECT count(*) FROM users")
        n = cur.fetchone()[0]
        print(f"  users rows     : {n}")
        if n == 0:
            FAIL.append("`users` table is empty — no accounts exist to log in with")
        else:
            cur.execute("""SELECT username, role, team_id,
                                  CASE WHEN password_hash IS NULL OR password_hash = ''
                                       THEN 'EMPTY' ELSE left(password_hash, 7) END
                           FROM users ORDER BY id LIMIT 8""")
            print("\n    username        role     team  hash")
            for u, role, tid, hp in cur.fetchall():
                flag = "  ← hash missing" if hp == "EMPTY" else ""
                print(f"    {str(u):<15} {str(role):<8} {str(tid):<5} {hp}{flag}")
                if hp == "EMPTY":
                    FAIL.append(f"user '{u}' has no password hash")

    cur.close()
    conn.close()
except Exception as e:
    print("  DATABASE FAILED:")
    traceback.print_exc()
    FAIL.append(f"database: {e}")


# ── 4. the actual login path ──────────────────────────────────────────────────
section("4. Reproduce the login handler")
try:
    from database import get_connection
    from passlib.context import CryptContext
    pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("SELECT id, username, password_hash, role, team_id FROM users WHERE username = %s", ("team1",))
    row = cur.fetchone()
    cur.close(); conn.close()

    if not row:
        print("  'team1' does not exist → the real endpoint would return 401, not 500")
        FAIL.append("no user named 'team1'")
    else:
        print(f"  found user     : {row[1]} (role={row[3]}, team_id={row[4]})")
        result = pwd.verify("wrongpass", row[2])
        print(f"  verify() ran   : returned {result}  → endpoint would return 401 correctly")
except Exception as e:
    print("  THIS is what's throwing the 500:")
    traceback.print_exc()
    FAIL.append(f"login path: {e}")


# ── verdict ───────────────────────────────────────────────────────────────────
section("VERDICT")
if FAIL:
    for f in FAIL:
        print(f"  ✗ {f}")
else:
    print("  Everything the login endpoint needs works here.")
    print("  If the browser still fails, the problem is CORS or a stale page.")
print()
