# One-off helper: derive a production .env from the local development one.
# Usage: uv run python scripts/make_prod_env.py <src.env> <dst.env>
import secrets
import sys

src, dst = sys.argv[1], sys.argv[2]
db_password = secrets.token_urlsafe(24)
admin_password = secrets.token_urlsafe(12)
overrides = {
    "APP_ENV": "production",
    "ADMIN_INITIAL_PASSWORD": admin_password,
    "ADMIN_SESSION_SECRET": secrets.token_urlsafe(32),
    "ADMIN_API_TOKEN": secrets.token_urlsafe(48),
    "POSTGRES_PASSWORD": db_password,
    # bind DB/Redis to loopback so they are not exposed to the intranet
    "POSTGRES_PORT": "127.0.0.1:5432",
    "REDIS_PORT": "127.0.0.1:6379",
    "DATABASE_URL": (
        f"postgresql+psycopg://research_radar:{db_password}@localhost:5432/research_radar"
    ),
}

lines = []
for raw in open(src, encoding="utf-8").read().splitlines():
    key = raw.split("=", 1)[0].strip() if "=" in raw else None
    if key in overrides:
        lines.append(f"{key}={overrides.pop(key)}")
    else:
        lines.append(raw)
for key, value in overrides.items():
    lines.append(f"{key}={value}")

open(dst, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
print(f"ADMIN_INITIAL_PASSWORD={admin_password}")
