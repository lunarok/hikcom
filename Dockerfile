FROM python:3.12-slim-bookworm

# The Hikvision SDK (lib/) is built for x86-64 Linux with glibc.
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

CMD ["python", "-u", "hik.py"]
