#!/usr/bin/env bash
# Build no Render/Railway
set -o errexit
pip install -r requirements.txt
python manage.py check --deploy --fail-level WARNING
python manage.py collectstatic --noinput
python manage.py migrate --noinput
