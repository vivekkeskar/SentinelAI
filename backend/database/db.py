import os
import threading
import certifi
import mysql.connector
from mysql.connector import Error as MySQLError, PoolError
from mysql.connector.pooling import MySQLConnectionPool
from dotenv import load_dotenv

load_dotenv()

_pool_lock = threading.Lock()
_connection_pool = None
_TRANSIENT_ERRNOS = {2006, 2013, 2055}
_MAX_FALLBACK_CONNECTIONS = max(1, min(int(os.getenv("DB_MAX_FALLBACK_CONNECTIONS", "2")), 4))
_fallback_semaphore = threading.BoundedSemaphore(_MAX_FALLBACK_CONNECTIONS)


class _BoundedDirectConnection:
    """Wraps a direct fallback MySQL connection so its slot is always released on close."""

    def __init__(self, connection, semaphore):
        self._connection = connection
        self._semaphore = semaphore
        self._released = False

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self):
        try:
            self._connection.close()
        finally:
            if not self._released:
                self._released = True
                self._semaphore.release()


def _acquire_direct_connection():
    acquired = _fallback_semaphore.acquire(timeout=2.0)
    if not acquired:
        raise PoolError("Database fallback connection limit reached. Please retry shortly.")
    try:
        conn = mysql.connector.connect(**_build_db_config())
    except Exception:
        _fallback_semaphore.release()
        raise
    return _BoundedDirectConnection(conn, _fallback_semaphore)


def _build_db_config():
    config = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "3306")),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "database": os.getenv("DB_NAME", "sentinelai_db"),
        "connection_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "15")),
    }

    if config["host"].endswith(".db.enzonic.com"):
        config.update({
            "use_pure": True,
            "ssl_disabled": False,
            "ssl_ca": certifi.where(),
            "ssl_verify_cert": True,
            "ssl_verify_identity": True,
        })

    return config


def _get_pool():
    global _connection_pool

    if _connection_pool is None:
        with _pool_lock:
            if _connection_pool is None:
                pool_size = max(1, min(int(os.getenv("DB_POOL_SIZE", "5")), 10))
                _connection_pool = MySQLConnectionPool(
                    pool_name="sentinelai_pool",
                    pool_size=pool_size,
                    pool_reset_session=True,
                    **_build_db_config(),
                )

    return _connection_pool


def is_transient_db_error(error):
    if isinstance(error, (mysql.connector.InterfaceError, mysql.connector.OperationalError)):
        return True
    return isinstance(error, MySQLError) and getattr(error, "errno", None) in _TRANSIENT_ERRNOS


def get_db_connection(use_pool=True):
    if not use_pool:
        return _acquire_direct_connection()

    connection = None
    try:
        connection = _get_pool().get_connection()
        if not connection.is_connected():
            connection.reconnect(attempts=1, delay=0)
        return connection
    except PoolError:
        # Pool temporarily exhausted; use a bounded direct fallback connection.
        return _acquire_direct_connection()
    except MySQLError as error:
        if connection is not None:
            safe_close(connection=connection)
        if is_transient_db_error(error):
            return _acquire_direct_connection()
        raise


def safe_close(cursor=None, connection=None):
    if cursor is not None:
        try:
            cursor.close()
        except Exception:
            pass
    if connection is not None:
        try:
            connection.close()
        except Exception:
            pass


if __name__ == "__main__":
    connection = get_db_connection()
    if connection.is_connected():
        print("SentinelAI connected to MySQL successfully!")
    connection.close()
