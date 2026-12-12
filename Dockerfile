FROM node:24-bookworm-slim AS jquery-build
WORKDIR /assets
RUN npm install --ignore-scripts --no-audit --no-fund --save-exact jquery@3.6.4

FROM python:3.12-trixie AS python-deps
ENV VIRTUAL_ENV=/opt/enms-venv
ENV PATH="/opt/enms-venv/bin:${PATH}"
RUN python -m venv "$VIRTUAL_ENV"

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

# Keep build tooling in python-deps; install Debian runtime tools and libraries here.
FROM python:3.12-slim-trixie
ARG ENMS_SOURCE_REVISION
LABEL org.opencontainers.image.revision=${ENMS_SOURCE_REVISION}
ENV ENMS_SOURCE_REVISION=${ENMS_SOURCE_REVISION}
ENV VIRTUAL_ENV=/opt/enms-venv
ENV PATH="/opt/enms-venv/bin:${PATH}"
RUN printf '%s\n' 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian trixie-backports main' > /etc/apt/sources.list.d/enms-backports.list && \
    apt-get update && apt-get upgrade -y --with-new-pkgs --no-remove && \
    apt-get install -y --no-install-recommends \
        ca-certificates curl git openssh-client/trixie-backports supervisor wget \
        libmariadb3 libxml2 libxslt1.1 libssl3t64 libffi8 libgssapi-krb5-2 libstdc++6 libyaml-0-2 libssh2-1t64 && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' openssh-client)" ge '1:10.4p1' && \
    ssh -V && rm -rf /var/lib/apt/lists/*
COPY --from=python-deps /opt/enms-venv /opt/enms-venv
RUN python -m pip check && \
    python -c 'import MySQLdb, ldap3, lxml.etree, netmiko, paramiko, ssh2.session' && \
    for tool in bash git ssh ansible supervisord wget; do command -v "$tool" || exit 1; done

ENV UNSEAL_VAULT_KEY1=key1
ENV UNSEAL_VAULT_KEY2=key2
WORKDIR /eNMS
COPY . /eNMS
COPY --from=jquery-build /assets/node_modules/jquery/dist/jquery.min.js /eNMS/eNMS/static/lib/jquery/jquery.min.js
CMD ["gunicorn", "-c", "gunicorn.py", "eNMS.server:server"]
