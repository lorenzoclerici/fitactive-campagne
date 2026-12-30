#!/bin/bash
# Doppio clic per accendere la piattaforma FitActive e aprirla nel browser.
# La piattaforma resta accesa finché questa finestra del Terminale è aperta.
cd "$(dirname "$0")" || exit 1
URL="http://127.0.0.1:5051"

if curl -sf -o /dev/null --max-time 3 "$URL"; then
  echo "La piattaforma è già accesa: la apro nel browser."
  open "$URL"
  exit 0
fi

echo "Accendo la piattaforma… Lascia aperta questa finestra; chiudila per spegnerla."
# Appena risponde, apre il browser.
( for _ in $(seq 1 40); do sleep 0.5; curl -sf -o /dev/null --max-time 2 "$URL" && { open "$URL"; break; }; done ) &
exec .venv/bin/python run.py
