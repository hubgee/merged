#!/usr/bin/env bash
set -e
python manage.py makemigrations geography organizations clinics farmers terminology data_management plant_health recommendations
python manage.py migrate
