"""Gunicorn factory; create the app in the sole worker, without preloading."""
import os

from procurement_guru.web import create_app


def application():
    return create_app(config_path=os.environ.get('PROCUREMENT_GURU_CONFIG'))
