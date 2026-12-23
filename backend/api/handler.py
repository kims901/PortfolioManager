"""Lambda entry point for the API."""

from mangum import Mangum

from backend.api.app import app
from backend.shared.observability import setup_logging

setup_logging()
handler = Mangum(app, lifespan="off", api_gateway_base_path="/")
