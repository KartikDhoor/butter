"""HTTP Server bootstrap routine."""

from config import DEBUG, PORT


def run_server():
    print(f"Starting Taskflow server on port {PORT} (debug={DEBUG})")
