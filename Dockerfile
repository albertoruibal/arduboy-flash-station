FROM python:3.15.2-slim

ARG ARDUINO_CLI_VERSION=1.6.0

ENV ARDUINO_DIRECTORIES_DATA=/app/tools/.arduino15 \
    ARDUINO_DIRECTORIES_USER=/app/tools/.arduino15/user \
    ARDUINO_DIRECTORIES_DOWNLOADS=/app/tools/.arduino15/staging \
    HOME=/tmp \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates chromium curl git unzip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

RUN mkdir -p /app/tools/ArduinoSketch /app/library /app/catalog \
             /app/server /app/scripts /app/web \
    && curl -fsSL -o /tmp/arduino-cli.tar.gz \
       "https://github.com/arduino/arduino-cli/releases/download/v${ARDUINO_CLI_VERSION}/arduino-cli_${ARDUINO_CLI_VERSION}_Linux_64bit.tar.gz" \
    && tar -xzf /tmp/arduino-cli.tar.gz -C /app/tools arduino-cli \
    && rm /tmp/arduino-cli.tar.gz \
    && /app/tools/arduino-cli version

RUN /app/tools/arduino-cli config init --overwrite \
    && /app/tools/arduino-cli config add board_manager.additional_urls \
       https://raw.githubusercontent.com/MrBlinky/Arduboy-homemade-package/main/package_arduboy_homemade_index.json \
    && /app/tools/arduino-cli core update-index \
    && /app/tools/arduino-cli core install arduino:avr@1.8.8 \
    && /app/tools/arduino-cli core install arduboy-homemade:avr@1.4.1

COPY . /app

RUN chmod +x /app/ops/entrypoint.sh \
    && chown -R 1000:1000 /app/tools/.arduino15 /app/tools/ArduinoSketch \
                       /app/library /app/catalog

EXPOSE 4900

CMD ["sh", "/app/ops/entrypoint.sh"]
