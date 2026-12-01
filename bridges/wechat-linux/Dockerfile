FROM ubuntu:24.04 AS bridge
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:${PATH}"
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates build-essential python3 python3-dev python3-venv libsqlcipher-dev \
    && python3 -m venv /opt/venv && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/noticer-bridge
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt 'sqlcipher3>=0.6,<1'
COPY bridge/ ./bridge/
USER 1000:1000
EXPOSE 8090
CMD ["uvicorn", "bridge.daemon:app", "--host", "0.0.0.0", "--port", "8090", "--no-access-log"]

FROM bridge AS wechat-desktop
USER root
ARG WECHAT_DEB=wechat.deb
ARG WECHAT_DEB_SHA256
COPY ${WECHAT_DEB} /tmp/wechat.deb
RUN test -n "$WECHAT_DEB_SHA256" && printf '%s  %s\n' "$WECHAT_DEB_SHA256" /tmp/wechat.deb | sha256sum -c - \
    && apt-get update && apt-get install -y --no-install-recommends \
       /tmp/wechat.deb openbox xvfb xauth x11vnc novnc websockify supervisor dbus-x11 procps wmctrl \
    && apt-mark hold wechat \
    && rm -rf /var/lib/apt/lists/* /tmp/wechat.deb
COPY supervisord.conf ./
COPY desktop.sh ./
ENV DISPLAY=:99 WECHAT_HOME=/data/desktop XVFB_SCREEN=1280x800x24 BRIDGE_DIR=/opt/noticer-bridge \
    BRIDGE_VENV=/opt/venv BRIDGE_BIND_HOST=0.0.0.0 WECHAT_NOVNC_AUTOSTART=true \
    WECHAT_NOVNC_HOST=0.0.0.0 WECHAT_NOVNC_PORT=6080
USER 1000:1000
EXPOSE 6080
CMD ["/bin/bash", "/opt/noticer-bridge/desktop.sh", "start"]
