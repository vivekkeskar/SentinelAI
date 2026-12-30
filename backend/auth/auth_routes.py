
import jwt
from fastapi import APIRouter, HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field

from backend.database.db import get_db_connection, is_transient_db_error, safe_close
from backend.auth.security import (
    hash_password,
    verify_password,
    create_access_token,
    SECRET_KEY,
    ALGORITHM
)

router = APIRouter(prefix="/auth", tags=["Authentication"])
bearer_scheme = HTTPBearer(auto_error=False)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required"
        )

    try:
        payload = jwt.decode(
            credentials.credentials,
            SECRET_KEY,
            algorithms=[ALGORITHM]
        )

        if payload.get("type") != "access":
            raise ValueError("Invalid token type")

        user_id = int(payload["sub"])

    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )

    user = None
    for attempt in range(2):
        connection = None
        cursor = None

        try:
            connection = get_db_connection(use_pool=(attempt == 0))
            cursor = connection.cursor(dictionary=True)
            cursor.execute(
                "SELECT id, name, email FROM users WHERE id = %s",
                (user_id,)
            )
            user = cursor.fetchone()
            break
        except Exception as error:
            if attempt == 0 and is_transient_db_error(error):
                continue
            raise
        finally:
            safe_close(cursor, connection)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="User not found"
        )

    return user


@router.post("/register", status_code=201)
def register(request: RegisterRequest):
    name = request.name.strip()
    email = str(request.email).lower()

    if len(name) < 2:
        raise HTTPException(
            status_code=422,
            detail="Name must contain at least 2 characters"
        )

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT id FROM users WHERE email = %s",
            (email,)
        )

        if cursor.fetchone():
            raise HTTPException(
                status_code=409,
                detail="Email already registered"
            )

        hashed = hash_password(request.password)

        cursor.execute(
            """
            INSERT INTO users (name, email, password_hash)
            VALUES (%s, %s, %s)
            """,
            (name, email, hashed)
        )

        user_id = cursor.lastrowid
        connection.commit()

        return {
            "message": "Registration successful",
            "user_id": user_id
        }

    except HTTPException:
        raise

    except Exception as error:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass

        if getattr(error, "errno", None) == 1062:
            raise HTTPException(
                status_code=409,
                detail="Email already registered"
            ) from error

        raise

    finally:
        safe_close(cursor, connection)


@router.post("/login")
def login(request: LoginRequest):
    email = str(request.email).lower()

    user = None
    for attempt in range(2):
        connection = None
        cursor = None

        try:
            connection = get_db_connection(use_pool=(attempt == 0))
            cursor = connection.cursor(dictionary=True)
            cursor.execute(
                """
                SELECT id, name, email, password_hash
                FROM users
                WHERE email = %s
                """,
                (email,)
            )

            user = cursor.fetchone()
            break
        except Exception as error:
            if attempt == 0 and is_transient_db_error(error):
                continue
            raise
        finally:
            safe_close(cursor, connection)

    if user is None or not verify_password(
        request.password,
        user["password_hash"]
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password"
        )

    token = create_access_token(user["id"])

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"]
        }
    }


@router.get("/me")
def get_profile(current_user=Depends(get_current_user)):
    return current_user
