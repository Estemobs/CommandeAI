import discord
import asyncio
import json
import requests
import io
import ipaddress
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import cv2
import numpy as np
import urllib3.util.connection
from PIL import Image
from discord.ext import commands
from g4f.client import AsyncClient as AIAsyncClient

# g4f providers tried in this order, so that no API key is needed.
# Checked live on 2026-12-04 with g4f 9: only these answer without an account.
# (OperaAria 401, Qwen captcha, TeachAnything 403, Perplexity returns a sign-up notice.)
NO_KEY_PROVIDERS = [
    "Yqcloud",
    "G4FSpace",
    "Pollinations",  # named PollinationsAI before g4f 9; now needs proof-of-work credits
]

# File extensions accepted as images.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# Character limit per Discord message.
DISCORD_CHAR_LIMIT = 1900

IMAGE_FETCH_TIMEOUT = 15
IMAGE_FETCH_DEADLINE = 30  # total seconds for one download, redirects included
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000  # rejects decompression bombs before decoding
MAX_REDIRECTS = 3
ALLOWED_CONTENT_TYPES = ("application/octet-stream",)  # plus any image/*

_EASYOCR_READER = None

intents = discord.Intents.default()
intents.message_content = True
client = commands.Bot(command_prefix=".", intents=intents)


@client.event
async def on_ready():
    print("The bot is online")
    await client.change_presence(activity=discord.Game(name=".help"))


def _get_easyocr_reader():
    global _EASYOCR_READER
    try:
        import easyocr
    except ModuleNotFoundError:
        raise

    # Loading the OCR models is slow: do it only once.
    if _EASYOCR_READER is None:
        _EASYOCR_READER = easyocr.Reader(["fr"], gpu=False)
    return _EASYOCR_READER


# Extract the text of an image
def extract_text_from_image(image_bytes):
    try:
        img = Image.open(io.BytesIO(image_bytes))
        reader = _get_easyocr_reader()

        # Extract the text
        result = reader.readtext(np.array(img))

        # Join the extracted text
        extracted_text = " ".join([item[1] for item in result])

        return extracted_text

    except ModuleNotFoundError:
        raise ModuleNotFoundError(
            "EasyOCR is not installed. Run: "
            "pip install easyocr torch==2.5.1+cpu torchvision==0.20.1+cpu "
            "--extra-index-url https://download.pytorch.org/whl/cpu"
        )

    except Exception as e:
        print(f"Text extraction failed: {str(e)}")
        raise RuntimeError(f"An error occurred while extracting the text: {e}")


async def generate_ai_answer(prompt_text):
    last_error = None

    for provider_name in NO_KEY_PROVIDERS:
        try:
            ai_client = AIAsyncClient(provider=provider_name)
            response = await ai_client.chat.completions.create(
                model="",
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "Answer the following exercises or questions, "
                            "in the language they are written in: " + prompt_text
                        ),
                    }
                ],
            )
            content = response.choices[0].message.content
            if content and content.strip():
                print(f"g4f provider used: {provider_name}")
                return content

        except Exception as e:
            last_error = e
            print(f"Provider {provider_name} failed: {str(e)}")
            continue

    raise RuntimeError(f"No keyless g4f provider worked. Last error: {last_error}")


# Show the text extracted from an image
async def display_text(ctx, text):
    text = (text or "").strip()
    if not text:
        await ctx.send("No text found in the image.")
        return

    chunks = split_into_chunks(text, DISCORD_CHAR_LIMIT)

    for index, chunk in enumerate(chunks, start=1):
        title = "Extracted text" if len(chunks) == 1 else f"Extracted text ({index}/{len(chunks)})"
        embed = discord.Embed(title=title, description=chunk, color=0x3498db)
        await ctx.send(embed=embed)


def split_into_chunks(text, limit=DISCORD_CHAR_LIMIT):
    """Split a text into chunks, cutting at line breaks when possible."""
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            last_newline = text.rfind('\n', start, end)
            if last_newline > start:
                end = last_newline + 1
        chunks.append(text[start:end])
        start = end
    return chunks


def _resolve_host(host):
    """Return every IP address the host name resolves to."""
    return {info[4][0] for info in socket.getaddrinfo(host, None)}


def _normalize_host(host):
    return (host or "").strip("[]").rstrip(".").lower()


def _check_public_url(url):
    """Reject non-HTTP URLs and hosts that resolve to non-public addresses (SSRF).

    Returns (host, address): the connection must then go to that exact address.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Only http(s) links are accepted.")
    try:
        addresses = _resolve_host(parts.hostname)
    except OSError:
        raise ValueError("Host not found.") from None
    if not addresses:
        raise ValueError("Host not found.")
    for address in addresses:
        if not ipaddress.ip_address(address.split("%", 1)[0]).is_global:
            raise ValueError("Address not allowed.")
    return _normalize_host(parts.hostname), sorted(addresses)[0]


# DNS pinning: while a download runs, sockets may only open to the address that
# _check_public_url validated for that host. A second DNS answer (rebinding) or an
# environment proxy is never used. Thread-local because downloads run in to_thread.
_PINNED_HOSTS = threading.local()
_original_create_connection = urllib3.util.connection.create_connection


def _pinned_create_connection(address, *args, **kwargs):
    pins = getattr(_PINNED_HOSTS, "hosts", None)
    if pins is not None:
        host, port = address[0], address[1]
        pinned = pins.get(_normalize_host(host))
        if pinned is None:
            raise OSError(f"Connection refused to an unchecked host: {host}")
        address = (pinned, port)
    return _original_create_connection(address, *args, **kwargs)


urllib3.util.connection.create_connection = _pinned_create_connection


def download_image(
    image_url,
    *,
    timeout=IMAGE_FETCH_TIMEOUT,
    max_bytes=MAX_IMAGE_BYTES,
    deadline=IMAGE_FETCH_DEADLINE,
):
    """Download an image with a size cap, an overall deadline and SSRF checks.

    Redirects are followed manually so that every hop is checked.
    """
    stop_at = time.monotonic() + deadline
    url = image_url
    for _ in range(MAX_REDIRECTS + 1):
        remaining = stop_at - time.monotonic()
        if remaining <= 0:
            raise ValueError("The download took too long.")
        host, address = _check_public_url(url)
        _PINNED_HOSTS.hosts = {host: address}
        try:
            response = requests.get(url, timeout=min(timeout, remaining), stream=True, allow_redirects=False)
        finally:
            _PINNED_HOSTS.hosts = None
        with response:
            if response.is_redirect:
                location = (response.headers.get("Location") or "").strip()
                if not location:
                    raise ValueError("Invalid redirect.")
                url = urljoin(url, location)
                continue
            response.raise_for_status()

            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if not (content_type.startswith("image/") or content_type in ALLOWED_CONTENT_TYPES):
                raise ValueError("The URL does not point to an image.")

            data = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.monotonic() > stop_at:
                    raise ValueError("The download took too long.")
                if not chunk:
                    continue
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("The image file is too large.")
            break
    else:
        raise ValueError("Too many redirects.")

    if not data:
        raise ValueError("The downloaded image is empty.")
    return bytes(data)


def _is_expected_response(message, author, channel):
    """Accept only the answer from the same author in the same channel."""
    return message.author == author and message.channel == channel


# Improve the image quality
def improve_image_quality(image_url):
    image_bytes = download_image(image_url)
    try:
        width, height = Image.open(io.BytesIO(image_bytes)).size
    except Exception:
        raise ValueError("The downloaded image cannot be read.") from None
    if width * height > MAX_IMAGE_PIXELS:
        raise ValueError("The image has too many pixels.")
    img = np.array(bytearray(image_bytes), dtype=np.uint8)
    img = cv2.imdecode(img, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("The downloaded image cannot be read.")

    # Apply a filter to improve the image quality
    img = cv2.bilateralFilter(img, 9, 75, 75)

    # Convert the image to JPG
    ok, jpeg = cv2.imencode('.jpg', img)
    if not ok:
        raise ValueError("Could not encode the image as JPEG.")
    return jpeg.tobytes()


# Command that extracts and shows the text of an image
@client.command()
async def devoir(ctx):
    try:
        print("devoir command called")  # For debugging
        await ctx.send("Please send an image or a link to a valid image.")

        message = await client.wait_for(
            'message',
            timeout=60.0,
            check=lambda m: _is_expected_response(m, ctx.author, ctx.channel),
        )

        print("Message received")  # For debugging

        if message.attachments:
            attachment = message.attachments[0]
            image_url = attachment.url
            print(f"Attached image: {image_url}")  # For debugging
        elif message.content:
            image_url = message.content.strip().strip("<>")  # Discord wraps links as <url> to hide the preview
            print(f"Image link: {image_url}")  # For debugging
            if not urlsplit(image_url).path.lower().endswith(IMAGE_EXTENSIONS):
                return await ctx.send("Please send an image or a link to a valid image.")
        else:
            print("No image or link found")  # For debugging
            return await ctx.send("Please send an image or a link to a valid image.")

        # Improve the image quality
        try:
            improved_image_bytes = await asyncio.to_thread(improve_image_quality, image_url)
            print("Image improved")  # For debugging
        except Exception as e:
            print(f"Image improvement failed: {str(e)}")
            return await ctx.send("An error occurred while improving the image.")

        # Send the improved image
        try:
            await ctx.send("Improving the image...")
            # Show the image if needed
            # await ctx.send(file=discord.File(BytesIO(improved_image_bytes), filename="improve_image.jpg"))
            print("Image sent")  # For debugging
        except Exception as e:
            print(f"Sending the image failed: {str(e)}")
            return await ctx.send("An error occurred while sending the image.")

        # Extract the text of the image and show it
        try:
            text = await asyncio.to_thread(extract_text_from_image, improved_image_bytes)
            print(f"Extracted text: {text}")  # For debugging
            await display_text(ctx, text)
        except Exception as e:
            print(f"Text extraction failed: {str(e)}")
            return await ctx.send("An error occurred while extracting the text.")

        try:
            await ctx.send("Generating answers...")
            markdown_content = await generate_ai_answer(text)
            print(f"Generated answer: {markdown_content[:100]}")

        except Exception as e:
            print(f"AI generation failed: {str(e)}")
            return await ctx.send(
                "AI error: no keyless provider answered. Try again in a few minutes."
            )

        # Split the formatted text for Discord
        chunks = split_into_chunks(markdown_content, DISCORD_CHAR_LIMIT)

        # Send each chunk
        for index, chunk in enumerate(chunks, start=1):
            print(f"Chunk {index}:\n{chunk}\n{'-' * 50}")  # Print each chunk for checking
            embed = discord.Embed(description=f"\n{chunk}\n", color=0x00ff00)
            await ctx.send(embed=embed)

    except asyncio.TimeoutError:
        print("Timed out")
        return await ctx.send("You did not send an image in time.")


def _load_discord_token(path=None):
    """Load the Discord token without side effects at import time.

    The default path is next to this script, so the bot can be started from
    any working directory (systemd, cron).
    """
    secrets_path = Path(path) if path else Path(__file__).resolve().parent / "secrets.json"
    try:
        with secrets_path.open("r", encoding="utf-8") as file:
            secrets = json.load(file)
    except FileNotFoundError:
        raise FileNotFoundError(f"Secrets file not found: {secrets_path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{secrets_path} is not valid JSON: {exc}") from None
    if not isinstance(secrets, dict):
        raise ValueError(f"{secrets_path} must contain a JSON object.")

    token = secrets.get("discord_bot_token")
    if not token:
        raise ValueError(f"Key 'discord_bot_token' missing from {secrets_path}")
    return token


async def start_bot():
    """Run the bot; the client and its HTTP session are closed on exit."""
    async with client:
        await client.start(_load_discord_token())


if __name__ == "__main__":
    try:
        asyncio.run(start_bot())
    except KeyboardInterrupt:
        pass
