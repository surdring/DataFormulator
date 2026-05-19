# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import duckdb
import pandas as pd
from typing import Dict
import tempfile
import os
from contextlib import contextmanager
from dotenv import load_dotenv
import logging
import threading

logger = logging.getLogger(__name__)

class DuckDBManager:
    def __init__(self, local_db_dir: str, disabled: bool = False):
        # Store session db file paths
        self._db_files: Dict[str, str] = {}
        self._local_db_dir: str = local_db_dir
        self._disabled: bool = disabled
        # Thread-local storage for per-thread, per-session DuckDB connections
        self._local = threading.local()

    def _get_thread_connections(self) -> Dict[str, duckdb.DuckDBPyConnection]:
        """Return the thread-local connection map (session_id -> connection)."""
        if not hasattr(self._local, "connections"):
            self._local.connections = {}
        return self._local.connections

    def is_disabled(self) -> bool:
        """Check if the database manager is disabled"""
        return self._disabled

    @contextmanager
    def connection(self, session_id: str):
        """Get a DuckDB connection as a context manager with thread-local caching.

        When the database is enabled, connections are cached per-thread and per-session
        using ``threading.local()`` so repeated calls in the same worker thread can
        reuse the same DuckDB connection. On exceptions, the connection is closed and
        removed from the cache to avoid reusing a broken connection.

        When the database is disabled (in-memory mode), each context creates and
        closes its own transient connection without caching.
        """

        # Disabled mode: do not cache, always create a transient in-memory connection
        if self._disabled:
            conn = self.get_connection(session_id)
            try:
                yield conn
            finally:
                try:
                    conn.close()
                except Exception:
                    logger.exception("Error closing transient in-memory DuckDB connection")
            return

        # Normal mode: reuse per-thread, per-session connection
        connections = self._get_thread_connections()
        conn = connections.get(session_id)

        if conn is None:
            conn = self.get_connection(session_id)
            connections[session_id] = conn

        try:
            yield conn
        except Exception:
            # On error, close and remove from cache so that future calls get a fresh connection
            try:
                conn.close()
            except Exception:
                logger.exception("Error closing DuckDB connection for session %s", session_id)
            finally:
                if connections.get(session_id) is conn:
                    connections.pop(session_id, None)
            raise
    
    def get_connection(self, session_id: str) -> duckdb.DuckDBPyConnection:
        """Internal method to get or create a DuckDB connection for a session"""
        if self._disabled:
            return duckdb.connect(database=":memory:")
            
        # Get or create the db file path for this session
        if session_id not in self._db_files or self._db_files[session_id] is None:
            db_dir = self._local_db_dir if self._local_db_dir else tempfile.gettempdir()
            if not os.path.exists(db_dir):
                db_dir = tempfile.gettempdir()
            db_file = os.path.join(db_dir, f"df_{session_id}.duckdb")
            logger.debug(f"=== Creating new db file: {db_file}")
            self._db_files[session_id] = db_file
        else:
            logger.debug(f"=== Using existing db file: {self._db_files[session_id]}")
            db_file = self._db_files[session_id]
            
        # Create a fresh connection to the database file
        conn = duckdb.connect(database=db_file)

        return conn

    def close_session(self, session_id: str) -> None:
        """Close and remove any cached connection for the given session in this thread.

        This is primarily used when resetting or deleting a session database file to
        ensure that subsequent operations will create a fresh connection.
        """
        connections = getattr(self._local, "connections", None)
        if not connections:
            return

        conn = connections.pop(session_id, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.exception("Error closing DuckDB connection for session %s", session_id)

env = load_dotenv()

# Initialize the DB manager
db_manager = DuckDBManager(
    local_db_dir=os.getenv('LOCAL_DB_DIR'),
    disabled=os.getenv('DISABLE_DATABASE', 'false').lower() == 'true'
)