FROM node:24-bookworm-slim AS jquery-build
WORKDIR /assets
RUN npm install --ignore-scripts --no-audit --no-fund --save-exact jquery@3.6.4

FROM ubuntu:24.04 AS python-deps
# Refresh signed metadata before retrying transient mirror sync failures.
RUN for attempt in 1 2 3; do \
      if apt-get -o APT::Update::Error-Mode=any update && \
         apt-get upgrade -y --with-new-pkgs --no-remove && \
         apt-get install -y --no-install-recommends \
        ca-certificates build-essential pkg-config python3.12-dev python3.12-venv default-libmysqlclient-dev; then break; fi; \
      test "$attempt" -lt 3 || exit 1; \
      rm -rf /var/lib/apt/lists/*; sleep "$((attempt * 15))"; \
    done && \
    rm -rf /var/lib/apt/lists/*
ENV VIRTUAL_ENV=/opt/enms-venv
ENV PATH="/opt/enms-venv/bin:${PATH}"
RUN python3.12 -m venv "$VIRTUAL_ENV"

# Copy only the requirements files first to cache dependencies
COPY build/requirements/requirements.txt /tmp/requirements.txt
COPY build/requirements/requirements_db.txt /tmp/requirements_db.txt
COPY build/requirements/requirements_dev.txt /tmp/requirements_dev.txt
COPY build/requirements/requirements_optional.txt /tmp/requirements_optional.txt

# Install Python dependencies
RUN python -m pip install --upgrade 'pip==26.3'
RUN pip install -r /tmp/requirements.txt
RUN pip install -r /tmp/requirements_db.txt
RUN pip install -r /tmp/requirements_dev.txt
RUN pip install -r /tmp/requirements_optional.txt

# Keep build tooling in python-deps; use Ubuntu security updates in the runtime.
FROM ubuntu:24.04
ARG ENMS_SOURCE_REVISION
LABEL org.opencontainers.image.revision=${ENMS_SOURCE_REVISION}
ENV ENMS_SOURCE_REVISION=${ENMS_SOURCE_REVISION}
ENV VIRTUAL_ENV=/opt/enms-venv
ENV PATH="/opt/enms-venv/bin:${PATH}"
# Refresh signed metadata before retrying transient mirror sync failures.
RUN for attempt in 1 2 3; do \
      if apt-get -o APT::Update::Error-Mode=any update && \
         apt-get upgrade -y --with-new-pkgs --no-remove && \
         apt-get install -y --no-install-recommends \
        ca-certificates curl git openssh-client supervisor wget python3.12 \
        libmariadb3 libmysqlclient21 libxml2 libxslt1.1 libssl3t64 libffi8 libgssapi-krb5-2 libstdc++6 libyaml-0-2 libssh2-1t64; then break; fi; \
      test "$attempt" -lt 3 || exit 1; \
      rm -rf /var/lib/apt/lists/*; sleep "$((attempt * 15))"; \
    done && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' openssh-client)" ge '1:9.6p1-3ubuntu13.18' && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libxml2)" ge '2.9.14+dfsg-1.3ubuntu3.8' && \
    dpkg-query -W openssh-client libxml2 python3.12 && rm -rf /var/lib/apt/lists/*
COPY --from=python-deps /opt/enms-venv /opt/enms-venv
RUN python -m pip check && \
    python -c 'import MySQLdb, ldap3, lxml.etree, netmiko, paramiko, ssh2.session' && \
    for tool in bash git ssh ansible supervisord wget; do command -v "$tool" || exit 1; done

WORKDIR /eNMS
COPY . /eNMS
COPY files/migrations/examples/device.yaml files/migrations/examples/link.yaml \
    files/migrations/examples/service.yaml files/migrations/examples/network.yaml \
    files/migrations/examples/workflow_edge.yaml files/migrations/examples/task.yaml \
    files/migrations/examples/pool.yaml files/migrations/examples/user.yaml \
    files/migrations/examples/group.yaml files/migrations/examples/credential.yaml \
    files/migrations/examples/file.yaml /opt/enms-demo/
COPY --from=jquery-build /assets/node_modules/jquery/dist/jquery.min.js /eNMS/eNMS/static/lib/jquery/jquery.min.js
ENTRYPOINT ["python", "/eNMS/build/docker/app-entrypoint.py"]
CMD ["gunicorn", "-c", "gunicorn.py", "eNMS.server:server"]
