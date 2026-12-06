#!/usr/bin/env bash
# Render build script for MedStep. Exit on the first failing command.
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate
