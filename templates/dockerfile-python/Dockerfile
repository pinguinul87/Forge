# syntax=docker/dockerfile:1

FROM python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS build
WORKDIR /app
COPY requirements.lock .
# Only ready-made packages with a known hash: nothing from the internet runs during the build.
RUN python -m venv /venv \
  && /venv/bin/pip install --no-cache-dir --require-hashes --only-binary=:all: --requirement requirements.lock

FROM python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
ENV PATH=/venv/bin:$PATH \
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=build /venv /venv
COPY src/app ./app
# A number, because Kubernetes cannot check a name against runAsNonRoot.
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "app"]
