import json

from backend.database.db import get_db_connection, is_transient_db_error, safe_close


def save_incident(logs, log_analysis, root_cause, solution, user_id, rag_sources=None):
    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor()
        cursor.execute(
            """
            INSERT INTO incidents
            (logs, log_analysis, root_cause, solution, user_id, rag_sources)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (logs, log_analysis, root_cause, solution, user_id, json.dumps(rag_sources or []))
        )

        connection.commit()
        return cursor.lastrowid

    except Exception:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
        raise

    finally:
        safe_close(cursor, connection)


def _execute_read(query, params, fetchone=False):
    for attempt in range(2):
        connection = None
        cursor = None

        try:
            connection = get_db_connection(use_pool=(attempt == 0))
            cursor = connection.cursor(dictionary=True)
            cursor.execute(query, params)
            return cursor.fetchone() if fetchone else cursor.fetchall()
        except Exception as error:
            if attempt == 0 and is_transient_db_error(error):
                continue
            raise
        finally:
            safe_close(cursor, connection)


def get_all_incidents(user_id):
    rows = _execute_read(
        """
        SELECT id, logs, created_at, rag_sources
        FROM incidents
        WHERE user_id = %s
        ORDER BY created_at DESC, id DESC
        """,
        (user_id,),
        fetchone=False,
    )
    return [decode_rag_sources(row) for row in rows]


def get_incident_by_id(incident_id, user_id):
    row = _execute_read(
        """
        SELECT id, logs, log_analysis, root_cause,
               solution, created_at, user_id, rag_sources
        FROM incidents
        WHERE id = %s AND user_id = %s
        """,
        (incident_id, user_id),
        fetchone=True,
    )
    return decode_rag_sources(row)


def decode_rag_sources(row):
    if row is not None:
        sources = row.get('rag_sources')
        if isinstance(sources, str):
            try:
                sources = json.loads(sources)
            except ValueError:
                sources = [sources] if sources else []
        row['rag_sources'] = sources or []
    return row
