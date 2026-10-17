# The Oversee server as a temporary demo on Render (server/deploy/render-demo.md).
#
# There is no persistent disk. The SQLite database, the screenshots and any
# published agent build live inside the container, and every deploy or restart
# starts from an empty database. specs/design.md §12 records this shortcut.
#
# Build from server/, so the context is the Django project only:
#   docker build -t oversee-server .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=oversee.settings.prod \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN pip install --no-cache-dir uv==0.12.24

# Dependencies before the code, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .

# collectstatic imports the production settings, which refuse to load without a
# secret key and allowed hosts. These placeholders exist only for this command;
# the real values are set on Render and read when the container starts.
RUN OVERSEE_SECRET_KEY=build-only-placeholder OVERSEE_ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput

RUN useradd --create-home oversee && chown -R oversee /app
USER oversee

EXPOSE 10000

# Every start is a fresh database: create the tables, then the organisation,
# policy, categories and the admin login from the environment, then serve.
# setup is safe to run again; with no username it would wait for typing that
# never comes, so a missing OVERSEE_DEMO_ADMIN_USERNAME stops the start instead.
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py setup --username \"${OVERSEE_DEMO_ADMIN_USERNAME:?set OVERSEE_DEMO_ADMIN_USERNAME}\" --password \"${OVERSEE_DEMO_ADMIN_PASSWORD:?set OVERSEE_DEMO_ADMIN_PASSWORD}\" && exec gunicorn oversee.wsgi:application --bind 0.0.0.0:${PORT:-10000} --workers 2 --timeout 60"]
