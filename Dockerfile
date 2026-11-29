# jolt as one small image.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    # No .pyc files, so the image runs with a read-only root filesystem.
    PYTHONDONTWRITEBYTECODE=1 \
    JOLT_CONFIG=/config/jolt.toml

WORKDIR /app
COPY backend/pyproject.toml ./
COPY backend/src ./src
RUN pip install .

# The commit the image was built from. Declared late, so a new commit does not invalidate the
# layers above.
ARG REVISION=""
ENV REVISION=$REVISION

# Unprivileged. Pings need no capability: Docker lets every group in a container open an
# unprivileged ICMP socket (net.ipv4.ping_group_range).
USER 1000:1000

# Healthy while every device's watch is running.
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD ["jolt", "healthcheck"]
ENTRYPOINT ["jolt"]
CMD ["run"]
