"""Punto di ingresso per Vercel: la piattaforma online (accesso solo con il link, database Turso)."""
from app import create_app

app = create_app(hosted=True)
