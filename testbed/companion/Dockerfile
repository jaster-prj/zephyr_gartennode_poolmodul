FROM python:3.13-slim AS pool-model-builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY testbed/pool_model/pool_model.c /build/pool_model.c
COPY testbed/pool_model/pool_model.h /build/pool_model.h
RUN gcc -std=c99 -O2 -fPIC -shared pool_model.c -lm -o /libpool_model.so

FROM python:3.13-slim

WORKDIR /app
ENV POOL_MODEL_LIBRARY=/app/libpool_model.so
COPY testbed/companion/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=pool-model-builder /libpool_model.so /app/libpool_model.so
COPY testbed/companion/ ./
COPY testbed/node_behavior.py ./node_behavior.py
COPY testbed/profiles/poolmodule.json ./profiles/poolmodule.json
COPY testbed/pool_model/ ./pool_model/

CMD ["python", "companion.py"]
