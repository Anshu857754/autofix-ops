"""Create the first administrator using interactive prompts.

Run from the backend directory with the project virtual environment:
    python -m app.create_admin
"""
import asyncio
from getpass import getpass

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select

from app.database import SessionLocal
from app.models import User
from app.security import hash_password


async def main() -> None:
    try:
        email = str(TypeAdapter(EmailStr).validate_python(input("Admin email: "))).lower()
    except ValidationError:
        raise SystemExit("Enter a valid email address.") from None

    password = getpass("Admin password (12-128 characters): ")
    confirmation = getpass("Confirm admin password: ")
    if len(password) < 12 or len(password) > 128 or password != confirmation:
        raise SystemExit("Passwords must match and contain 12 to 128 characters.")

    async with SessionLocal() as session:
        if await session.scalar(select(User.id).where(User.email == email)):
            raise SystemExit("An account with this email already exists.")
        session.add(User(email=email, hashed_password=hash_password(password), role="admin"))
        await session.commit()
    print("Administrator account created.")


if __name__ == "__main__":
    asyncio.run(main())
