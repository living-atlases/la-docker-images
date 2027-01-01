# syntax=docker/dockerfile:1.4
# ${SERVICE_NAME} - ${DESCRIPTION}
# Custom Dockerfile (build.py uses this verbatim, with ${...} substitution).
#
# Airflow image for la-docker-compose's NO-AWS pipelines-airflow overlay: the official
# Airflow image plus the docker CLI (the overlay's shim runs `docker exec la_pipelines`
# over the host's socket) and the Python providers the pipelines-airflow DAGs import.
# la-docker-compose pulls it as livingatlases/la-airflow-overlay:<version> (its
# airflow_overlay_image_version) instead of building it on the pipelines host on every
# deploy. Its overlay/pipelines-airflow/compose/Dockerfile.airflow is the host-build
# fallback: change both together, with a new version.
#
# The overlay's own code (sitecustomize.py, pa_local_compute.py, seed.sh, variables) is
# not in the image: la-docker-compose mounts it at /opt/overlay.
FROM ${BASE_IMAGE}

# Consume build.py's --build-arg values quietly (silences "unused build-arg" warnings)
ARG REGISTRY=""
ARG BUILD_METHOD=derived
ARG VERSION=latest
ARG BUILD_DIR=.
ARG COMMIT=HEAD

USER root
# CACHE_BYPASS (a timestamp from build.py) keeps this layer from being reused from cache.
# Pending distro updates plus the brotli minimum (CVE-2026-111497): curl and libcurl in
# the base link libbrotli1.
# msodbcsql18 (Microsoft's ODBC driver, in the base for the MSSQL provider) is held at the
# base's version: its newer package refuses to install unless ACCEPT_EULA=Y, i.e. unless
# whoever builds this accepts Microsoft's licence, and the DAGs never talk to MSSQL.
ARG CACHE_BYPASS=0
COPY scripts/security-upgrade.sh /usr/local/bin/security-upgrade.sh
RUN apt-mark hold msodbcsql18 && echo "cache bypass: ${CACHE_BYPASS}" && sh /usr/local/bin/security-upgrade.sh

# docker CLI only (it talks to the host daemon through the mounted socket).
RUN apt-get update \
 && apt-get install -y --no-install-recommends docker.io \
 && rm -rf /var/lib/apt/lists/*

USER ${RUN_USER}
# Providers/libraries used by the DAGs (amazon -> EMR symbols the overlay swaps;
# slack -> notifications; oauth2 -> jwt_auth.py).
# requests_oauth2client pinned to pipelines-airflow/dags/requirements.txt (==1.1.0):
# export_event_core_dag.py imports `BearerAuth`, which newer releases removed/renamed.
# certifi is a floor, not a pin: requests and boto3 verify TLS against certifi's own
# bundle, not /etc/ssl/certs, and >= 2026.10.23 is the first release without the
# distrusted eMudhra roots.
RUN pip install --no-cache-dir \
      "apache-airflow-providers-amazon==8.23.0" \
      "apache-airflow-providers-slack" \
      "requests_oauth2client==1.1.0" \
      "boto3>=1.34" \
      "certifi>=2026.10.23"

# Providers the base ships and no DAG imports (pipelines-airflow's DAGs use amazon, slack
# and core operators only), removed with the libraries only they pull in: each carried a
# critical or KEV finding the library CVE gate stops on (build #395, 2027-01-01) and that
# has no fix on Airflow 2.10. ssh/sftp: CVE-2026-94134, fixed in 7.0.0, which needs
# Airflow >= 2.11. pyarrow 16.1.0: CVE-2026-111497 (KEV), fixed in 26.0.1, which needs
# NumPy 2 (the base's pandas is built against 1.26); only google, snowflake, pandas-gbq
# and db-dtypes require it. snowflake: the connector and snowpark findings go with it.
# `pip check` keeps a removal that breaks a remaining package from building.
RUN pip uninstall -y \
      apache-airflow-providers-sftp \
      apache-airflow-providers-ssh \
      apache-airflow-providers-google \
      pandas-gbq \
      db-dtypes \
      apache-airflow-providers-snowflake \
      snowflake-snowpark-python \
      snowflake-sqlalchemy \
      snowflake-connector-python \
      pyarrow \
 && pip check

# CA roots distrusted after a compromise (eMudhra, 2026-10-17). This container is a TLS
# client: the DAGs fetch from outside. After pip: the script also checks the certifi
# bundles, and the base's certifi still carries those roots until the upgrade above.
USER root
COPY scripts/ca-distrust.sh /usr/local/bin/ca-distrust.sh
RUN sh /usr/local/bin/ca-distrust.sh
USER ${RUN_USER}

LABEL org.opencontainers.image.title="${SERVICE_NAME}"
LABEL org.opencontainers.image.description="${DESCRIPTION}"
LABEL org.opencontainers.image.base.name="${BASE_IMAGE}"
