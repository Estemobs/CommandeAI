FROM python:3.13-slim

# Use pipefail so that errors inside pipes are caught
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Install the required system packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget unzip ca-certificates fonts-liberation libasound2 libatk-bridge2.0-0 libatk1.0-0 libcups2 \
    libdbus-1-3 libdrm2 libgbm1 libgtk-3-0 libnspr4 libnss3 libgl1 libx11-xcb1 libxcomposite1 libxdamage1 \
    libxrandr2 xdg-utils git \
    && rm -rf /var/lib/apt/lists/*

# chrome-for-testing version
ENV CFT_VERSION=137.0.7151.68

# Download and extract Chrome
RUN wget -qO chrome-linux64.zip https://storage.googleapis.com/chrome-for-testing-public/${CFT_VERSION}/linux64/chrome-linux64.zip && \
    unzip chrome-linux64.zip -d /opt && rm chrome-linux64.zip

# Download and extract ChromeDriver
RUN wget -qO chromedriver-linux64.zip https://storage.googleapis.com/chrome-for-testing-public/${CFT_VERSION}/linux64/chromedriver-linux64.zip && \
    unzip chromedriver-linux64.zip -d /opt && rm chromedriver-linux64.zip

ENV PATH="/opt/chrome-linux64:/opt/chromedriver-linux64:${PATH}"

# Clone the repository (build-time snapshot; the entrypoint updates it at startup)
RUN git clone --branch master --single-branch https://github.com/Estemobs/CommandeAI.git /app

WORKDIR /app

# Install the Python dependencies (with selenium)
RUN pip install --no-cache-dir -r requirements.txt
RUN md5sum requirements.txt | cut -d' ' -f1 > /app/.requirements.hash

# Watch and auto-reload script
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV GITEM_REPO_URL=https://github.com/Estemobs/CommandeAI.git \
    GITEM_BRANCH=master \
    POLL_INTERVAL_SECONDS=600 \
    BOT_SCRIPT=commande_ai.py \
    LIST_PATH=/app

ENTRYPOINT ["/entrypoint.sh"]
