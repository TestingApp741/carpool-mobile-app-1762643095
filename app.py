import os
import sys
import argparse
import logging
import random
import socket
from pathlib import Path
from flask import Flask, send_from_directory, jsonify, request

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Initialize Flask app
app = Flask(__name__)

# Configure JSON responses to ensure consistent behavior
app.config['JSONIFY_PRETTYPRINT_REGULAR'] = False
app.config['JSON_SORT_KEYS'] = False

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
)
logger = logging.getLogger(__name__)

# Define the base directory for serving static files like test_index.html
BASE_DIR = Path(__file__).resolve().parent

@app.route('/')
def serve_smoke_test():
    """
    Serve the smoke-test HTML page to verify UI rendering without static folders.
    """
    filename = 'test_index.html'
    file_path = BASE_DIR / filename
    if not file_path.is_file():
        logger.error(f"Smoke test file '{filename}' not found in {BASE_DIR}")
        return "Smoke test file not found.", 404
    return send_from_directory(BASE_DIR, filename)

@app.route('/api/health', methods=['GET'])
def health_check():
    """
    Health check endpoint for automated monitoring.
    Returns a JSON object indicating service status.
    """
    return jsonify({"status": "ok"})

def find_free_port():
    """
    Find a free port on localhost by binding to port 0.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]

def parse_cli_args():
    """
    Parse command line arguments for host and port.
    """
    parser = argparse.ArgumentParser(description="Run the Carpool Flask server.")
    parser.add_argument('--host', type=str, default='0.0.0.0',
                        help='Host IP address to listen on (default: 0.0.0.0)')
    parser.add_argument('--port', type=int,
                        help='Port number to listen on (default: env PREVIEW_SERVER_PORT or PORT or random free port)')
    args = parser.parse_args()
    return args.host, args.port

def get_port_from_env():
    """
    Retrieve port from environment variables if set.
    """
    for env_var in ('PREVIEW_SERVER_PORT', 'PORT'):
        port_str = os.getenv(env_var)
        if port_str:
            try:
                port = int(port_str)
                if 1 <= port <= 65535:
                    return port
                else:
                    logger.warning(f"Environment variable {env_var}={port} is out of valid port range.")
            except ValueError:
                logger.warning(f"Environment variable {env_var}={port_str} is not a valid integer.")
    return None

if __name__ == "__main__":
    host, port = parse_cli_args()

    if port is None:
        port = get_port_from_env()

    if port is None:
        port = find_free_port()
        logger.info(f"No port specified via CLI or environment; selected random free port {port}")

    logger.info(f"Starting Flask app on {host}:{port} (debug=False)")
    # Run the app with debug=False to avoid multiprocessing semaphore leaks
    app.run(host=host, port=port, debug=False)