"""Run:  python -m adapter --config config/adapter.yaml"""
import argparse
import logging

import uvicorn

from .app import create_app

parser = argparse.ArgumentParser(description="IEC 104 adapter")
parser.add_argument("--config", default="config/adapter.yaml")
args = parser.parse_args()

app = create_app(args.config)
settings = app.state.settings
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
uvicorn.run(app, host=settings.api.get("host", "0.0.0.0"), port=int(settings.api.get("port", 8080)), log_level="warning")
