# Discord AI bot

This Discord bot helps with exercises: it reads the text of an image and asks an AI for the answers.

![Example conversation: a member runs .devoir and sends the photo of an exercise; the bot shows the extracted text, then the answers](docs/images/devoir-example.png)

*Example with demo data (illustration, not a screenshot). The AI can be wrong: check its answers.*

## Features

- Extract the text of images uploaded to Discord
- Improve the image quality before processing
- Generate answers to exercises with g4f (no OpenAI API key)
- Format and show the extracted text in Discord messages

## Quick start (Linux, macOS)

1. Create a bot in the [Discord developer portal](https://discord.com/developers/applications), enable the **Message Content** intent, and copy its token.
2. Download `CommandeAI-X.Y.Z.zip` from the latest release and unzip it.
3. In the folder, run:

   ```bash
   ./start.sh
   ```

The script needs Python 3.13 or newer. It installs the dependencies (a large download: PyTorch and EasyOCR), asks for the token the first time, then starts the bot. Run it again to restart the bot.

## Manual installation

1. Create and activate a Python virtual environment:
    ```bash
    python3 -m venv venv
    source venv/bin/activate
    ```

2. Install the required dependencies:
    ```bash
    pip install -r requirements.txt
    ```
    This file also includes the OCR dependencies (EasyOCR + PyTorch CPU) that the `.devoir` command needs.

3. Create a `secrets.json` file in the same folder as the script with your Discord bot token (copy `secrets.json.example` and replace the token):
    ```json
    {
      "discord_bot_token": "YOUR_BOT_TOKEN_HERE"
    }
    ```

## Run with Docker

The files are in `docker/`:
```bash
cd docker
cp ../secrets.json.example secrets.json   # then put the token in it
docker compose up -d --build
```
The container runs the `master` branch of the GitHub repository, looks for new commits every 10 minutes (`POLL_INTERVAL_SECONDS`) and restarts the bot when there are some.

## Usage

To start the bot:
```
python commande_ai.py
```

Once it is online, use this command in any Discord channel where the bot has permissions:
`.devoir` (French for "homework")

The bot then:
1. Asks for an image or a link to an image
2. Processes the image
3. Extracts the text of the image (the OCR model is set to French)
4. Uses g4f to answer the exercises
5. Shows the results as formatted Discord messages

## Tests

The unit tests are in `tests/`. They need no Discord token; one of them needs EasyOCR, which `requirements.txt` installs:
```bash
pip install -r requirements.txt pytest
python -m pytest tests/
```

The CI (GitHub Actions) runs flake8, `compileall` and pytest on every push and PR.

## Project status

The features described above are available. See [CHANGELOG.md](CHANGELOG.md) for the versions. Renovate automates the dependency updates.

## Known limits

- The bot relies on [`g4f`](https://github.com/xtekky/gpt4free) with unofficial free providers (Yqcloud, G4FSpace, Pollinations; checked on 4 December 2026). None of them is guaranteed to be stable: they can change or stop working without notice. No OpenAI token is needed, but the AI answers depend on their availability.
- The bot needs the privileged **Message Content** intent. Enable it in the [Discord developer portal](https://discord.com/developers/applications) if the bot does not receive the content of messages.

## Contributing

Contributions are welcome! Feel free to open a pull request.

## License

This project is under the MIT license. See [LICENSE](LICENSE) for details.
