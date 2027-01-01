# syntax=docker/dockerfile:1.4
# ${SERVICE_NAME} - ${DESCRIPTION}
# Custom Dockerfile (build.py uses this verbatim, with ${...} substitution).
#
# gbif2biocache converts GBIF's interpreted Parquet exports into biocache Solr documents
# and sends them to a SolrCloud, without la-pipelines. It is a batch tool, not a server:
# each step is a `docker run --rm` that exits with the step's code (0 done, 1 failed,
# 3 stopped with work left), so nothing here listens on a port.
#
#   docker run --rm -v /data/gbif2biocache:/data/gbif2biocache \
#     livingatlases/gbif2biocache:<version> python scripts/whole-index/convert-all.py
#
# The work folder (G2B_WORK, default /data/gbif2biocache) holds the exact coordinates of
# sensitive records: mount it from a folder only the image's user can read.
# The VM install (the generator's gbif2biocache role) runs the same code from the same
# tag; this image is for hosts that run everything in docker.

# --- Source: the tagged commit, checked out exactly --------------------------------------
FROM ${BASE_IMAGE} AS source
ARG COMMIT=HEAD
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# A fetch by commit, and a check that HEAD is that commit: a tag can move, a sha cannot.
RUN git init -q /src \
 && git -C /src fetch -q --depth 1 "${REPO}" "${COMMIT}" \
 && git -C /src checkout -q FETCH_HEAD \
 && test "$(git -C /src rev-parse HEAD)" = "${COMMIT}" \
 && rm -rf /src/.git

# --- Runtime -------------------------------------------------------------------------------
FROM ${BASE_IMAGE}

# Consume build.py's --build-arg values quietly (silences "unused build-arg" warnings)
ARG REGISTRY=""
ARG BUILD_METHOD=derived
ARG VERSION=latest
ARG BUILD_DIR=.
ARG COMMIT=HEAD

USER root
# CACHE_BYPASS (a timestamp from build.py) keeps this layer from being reused from cache.
ARG CACHE_BYPASS=0
COPY scripts/security-upgrade.sh /usr/local/bin/security-upgrade.sh
RUN echo "cache bypass: ${CACHE_BYPASS}" && sh /usr/local/bin/security-upgrade.sh

# convert-all.py runs each convert under GNU time (/usr/bin/time -f) for its time and memory:
# without it every resource fails before it starts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends time \
 && rm -rf /var/lib/apt/lists/*

# A fixed uid, so a host folder can be given to it before the first run.
RUN groupadd --gid 1000 ${RUN_USER} \
 && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin ${RUN_USER} \
 && install -d -o 1000 -g 1000 -m 0700 /data/gbif2biocache

# Pinned: the project's pyproject only gives floors. PIP_CONSTRAINT also reaches the build
# backend (hatchling), which pip installs in its own isolated environment.
ENV VIRTUAL_ENV=/opt/gbif2biocache/.venv \
    PIP_CONSTRAINT=/opt/gbif2biocache/constraints.txt \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
ENV PATH="${VIRTUAL_ENV}/bin:${PATH}"
COPY --from=source /src /opt/gbif2biocache
RUN printf '%s\n' \
      "duckdb==2.0.1" \
      "fastavro==1.16.0" \
      "pillow==13.0.0" \
      "hatchling==1.33.0" \
      "packaging==26.4" \
      "pathspec==1.1.1" \
      "pluggy==1.7.0" \
      "tomlkit==0.15.3" \
      "trove-classifiers==2026.9.21.13" \
      > "${PIP_CONSTRAINT}" \
 && python -m venv "${VIRTUAL_ENV}" \
 && pip install "/opt/gbif2biocache[whole-index,geocode]" \
 && pip check

# CA roots distrusted after a compromise. This container is a TLS client: it downloads the
# exports from the bucket and talks to Solr and the collectory over https.
COPY scripts/ca-distrust.sh /usr/local/bin/ca-distrust.sh
RUN sh /usr/local/bin/ca-distrust.sh

USER ${RUN_USER}
# The geocoder loads DuckDB's spatial extension; installed now, so a run needs no download
# from extensions.duckdb.org (it lands in the user's ~/.duckdb).
RUN python -c "import duckdb; duckdb.connect().execute('INSTALL spatial')"

WORKDIR /opt/gbif2biocache
ENV G2B_WORK=/data/gbif2biocache \
    PYTHONUNBUFFERED=1
CMD ["gbif2biocache", "--help"]

LABEL org.opencontainers.image.title="${SERVICE_NAME}"
LABEL org.opencontainers.image.description="${DESCRIPTION}"
LABEL org.opencontainers.image.base.name="${BASE_IMAGE}"
LABEL org.opencontainers.image.source="${REPO}"
LABEL org.opencontainers.image.revision="${COMMIT}"
LABEL org.opencontainers.image.version="${VERSION}"
