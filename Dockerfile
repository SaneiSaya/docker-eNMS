FROM node:24-bookworm-slim AS jquery-build
WORKDIR /assets
RUN npm install --ignore-scripts --no-audit --no-fund --save-exact jquery@3.6.4

# Set the base image
FROM python:3.12-trixie
ARG ENMS_SOURCE_REVISION
LABEL org.opencontainers.image.revision=${ENMS_SOURCE_REVISION}
ENV ENMS_SOURCE_REVISION=${ENMS_SOURCE_REVISION}

# Set environment variables
ENV UNSEAL_VAULT_KEY1=key1
ENV UNSEAL_VAULT_KEY2=key2
# Add more environment variables if needed...

# Install required packages
# Upgrade existing packages from the same Debian release before adding runtime tools.
RUN apt-get update && apt-get upgrade -y --with-new-pkgs --no-remove && apt-get install -y git supervisor wget && \
    rm -rf /var/lib/apt/lists/*

# Create and set work directory
WORKDIR /eNMS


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

# Copy the local directory content into the container
COPY . /eNMS

# Install newer jQuery 3.6.4 and copy to static directory
COPY --from=jquery-build /assets/node_modules/jquery/dist/jquery.min.js /eNMS/eNMS/static/lib/jquery/jquery.min.js

# Set the command to run when the container starts
WORKDIR /eNMS
CMD ["gunicorn", "-c", "gunicorn.py", "eNMS.server:server"]
