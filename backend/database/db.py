import os
import certifi
import mysql.connector
from dotenv import load_dotenv

load_dotenv()


def get_db_connection():
    config = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "3306")),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "database": os.getenv("DB_NAME", "sentinelai_db")
    }

    if config["host"].endswith(".db.enzonic.com"):
        config.update({
            "connection_timeout": 60,
            "use_pure": True,
            "ssl_disabled": False,
            "ssl_ca": certifi.where(),
            "ssl_verify_cert": True,
            "ssl_verify_identity": True
        })

    return mysql.connector.connect(**config)


if __name__ == "__main__":
    connection = get_db_connection()
    if connection.is_connected():
        print("SentinelAI connected to MySQL successfully!")
    connection.close()
