#!/bin/sh
python manage.py migrate && gunicorn backend.wsgi:application
