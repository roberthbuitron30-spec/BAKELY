#!/usr/bin/env bash
# Render ejecuta este script en cada despliegue.
set -o errexit

pip install --upgrade pip
pip install -r requirements.txt

python manage.py collectstatic --no-input
python manage.py migrate --no-input

# Maestros (idempotente). Con SEED_DEMO=1 carga además la demo de 4 meses,
# solo la primera vez (si la base ya tiene operación, se omite sola).
if [ "${SEED_DEMO:-0}" = "1" ]; then
  python manage.py seed_bakely --demo
else
  python manage.py seed_bakely
fi
