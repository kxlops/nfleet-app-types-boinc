FROM ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

# Official BOINC client Linux package (Ubuntu 24.04 / noble, amd64) from BOINC/boinc GitHub Releases.
ARG BOINC_VERSION=8.2.13
ARG BOINC_RELEASE_TAG=client_release/8.2/8.2.13
ARG BOINC_DEB=boinc-client_8.2.13-4393_amd64_noble.deb
ARG BOINC_DEB_SHA256=02e800e130ce29b22cef2f6cffa89435b318e66fba5188b702ae8257ecc58589

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl python3 tzdata \
    && curl -fSL --retry 3 "https://github.com/BOINC/boinc/releases/download/${BOINC_RELEASE_TAG}/${BOINC_DEB}" -o "/tmp/${BOINC_DEB}" \
    && echo "${BOINC_DEB_SHA256}  /tmp/${BOINC_DEB}" | sha256sum -c - \
    && apt-get install -y --no-install-recommends "/tmp/${BOINC_DEB}" \
    && rm -f "/tmp/${BOINC_DEB}" \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/local/bin/boinc /usr/bin/boinc \
    && ln -sf /usr/local/bin/boinccmd /usr/bin/boinccmd \
    && /usr/bin/boinc --version \
    && /usr/bin/boinccmd -V

WORKDIR /var/lib/boinc
USER 31416:31416
