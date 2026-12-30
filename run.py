#!/usr/bin/env python3
"""Avvia la piattaforma in locale:  .venv/bin/python run.py  →  http://127.0.0.1:5051"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    # Solo sul proprio computer (127.0.0.1). Per metterla online serve un server vero (es. gunicorn) dietro HTTPS.
    app.run(host="127.0.0.1", port=5051, debug=False, threaded=True)
