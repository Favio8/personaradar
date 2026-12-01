import os

from pwdlib import PasswordHash
from sqlalchemy import select

from app.db.models import AdminUser
from app.db.session import SessionLocal

password_hash = PasswordHash.recommended()

new_password = os.environ["ADMIN_INITIAL_PASSWORD"]
with SessionLocal() as session:
    user = session.scalar(select(AdminUser).where(AdminUser.username == "admin"))
    if user is None:
        print("NO admin user found")
    else:
        user.password_hash = password_hash.hash(new_password)
        user.token_version += 1
        session.commit()
        print("admin password reset OK, token_version:", user.token_version)
