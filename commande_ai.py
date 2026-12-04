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

# Providers g4f essayes en priorite pour eviter toute cle API.
# Checked live on 2026-12-04 with g4f 9: only these answer without an account.
# (OperaAria 401, Qwen captcha, TeachAnything 403, Perplexity returns a sign-up notice.)
NO_KEY_PROVIDERS = [
    "Yqcloud",
    "G4FSpace",
    "Pollinations",  # named PollinationsAI before g4f 9; now needs proof-of-work credits
]

# Extensions de fichiers acceptees comme image.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# Limite de caracteres par message Discord.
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
    print("Le bot est en ligne")
    await client.change_presence(activity=discord.Game(name=".help"))


def _get_easyocr_reader():
    global _EASYOCR_READER
    try:
        import easyocr
    except ModuleNotFoundError:
        raise

    # Le chargement des modeles OCR est lourd: on le fait une seule fois.
    if _EASYOCR_READER is None:
        _EASYOCR_READER = easyocr.Reader(["fr"], gpu=False)
    return _EASYOCR_READER


# Fonction pour extraire le texte d'une image
def extract_text_from_image(image_bytes):
    try:
        img = Image.open(io.BytesIO(image_bytes))
        reader = _get_easyocr_reader()

        # Extrait le texte
        result = reader.readtext(np.array(img))

        # Rassemble le texte extrait
        extracted_text = " ".join([item[1] for item in result])

        return extracted_text

    except ModuleNotFoundError:
        raise ModuleNotFoundError(
            "EasyOCR n'est pas installe. Executez: "
            "pip install easyocr torch==2.5.1+cpu torchvision==0.20.1+cpu "
            "--extra-index-url https://download.pytorch.org/whl/cpu"
        )

    except Exception as e:
        print(f"Erreur lors de l'extraction du texte : {str(e)}")
        raise RuntimeError(f"Une erreur s'est produite lors de l'extraction du texte : {e}")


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
                        "content": "Repondez aux exercices ou questions qui suivent : " + prompt_text,
                    }
                ],
            )
            content = response.choices[0].message.content
            if content and content.strip():
                print(f"Provider g4f utilise: {provider_name}")
                return content

        except Exception as e:
            last_error = e
            print(f"Provider {provider_name} en echec: {str(e)}")
            continue

    raise RuntimeError(f"Aucun provider g4f sans cle n'a fonctionne. Derniere erreur: {last_error}")


# Fonction pour afficher le texte extrait d'une image
async def display_text(ctx, text):
    text = (text or "").strip()
    if not text:
        await ctx.send("Aucun texte détecté dans l'image.")
        return

    chunks = split_into_chunks(text, DISCORD_CHAR_LIMIT)

    for index, chunk in enumerate(chunks, start=1):
        title = "Texte extrait" if len(chunks) == 1 else f"Texte extrait ({index}/{len(chunks)})"
        embed = discord.Embed(title=title, description=chunk, color=0x3498db)
        await ctx.send(embed=embed)


def split_into_chunks(text, limit=DISCORD_CHAR_LIMIT):
    """Découpe un texte en morceaux respectant les sauts de ligne."""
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
        raise ValueError("Seuls les liens http(s) sont acceptés.")
    try:
        addresses = _resolve_host(parts.hostname)
    except OSError:
        raise ValueError("Hôte introuvable.") from None
    if not addresses:
        raise ValueError("Hôte introuvable.")
    for address in addresses:
        if not ipaddress.ip_address(address.split("%", 1)[0]).is_global:
            raise ValueError("Adresse non autorisée.")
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
            raise OSError(f"Connexion refusée vers un hôte non vérifié : {host}")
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
            raise ValueError("Téléchargement trop long.")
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
                    raise ValueError("Redirection invalide.")
                url = urljoin(url, location)
                continue
            response.raise_for_status()

            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if not (content_type.startswith("image/") or content_type in ALLOWED_CONTENT_TYPES):
                raise ValueError("L'URL ne pointe pas vers une image.")

            data = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.monotonic() > stop_at:
                    raise ValueError("Téléchargement trop long.")
                if not chunk:
                    continue
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("Image trop volumineuse.")
            break
    else:
        raise ValueError("Trop de redirections.")

    if not data:
        raise ValueError("L'image téléchargée est vide.")
    return bytes(data)


def _is_expected_response(message, author, channel):
    """Accept only the answer from the same author in the same channel."""
    return message.author == author and message.channel == channel


# Fonction pour améliorer la qualité de l'image
def improve_image_quality(image_url):
    image_bytes = download_image(image_url)
    try:
        width, height = Image.open(io.BytesIO(image_bytes)).size
    except Exception:
        raise ValueError("L'image téléchargée est illisible.") from None
    if width * height > MAX_IMAGE_PIXELS:
        raise ValueError("Image trop grande.")
    img = np.array(bytearray(image_bytes), dtype=np.uint8)
    img = cv2.imdecode(img, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("L'image téléchargée est illisible.")

    # appliquer un filtre pour améliorer la qualité de l'image
    img = cv2.bilateralFilter(img, 9, 75, 75)

    # convertir l'image en format JPG
    ok, jpeg = cv2.imencode('.jpg', img)
    if not ok:
        raise ValueError("Impossible d'encoder l'image en JPEG.")
    return jpeg.tobytes()


# Commande pour extraire et afficher le texte d'une image
@client.command()
async def devoir(ctx):
    try:
        print("Commande devoir appelée")  # Pour le débogage
        await ctx.send("Veuillez envoyer une image ou un lien vers une image valide.")

        message = await client.wait_for(
            'message',
            timeout=60.0,
            check=lambda m: _is_expected_response(m, ctx.author, ctx.channel),
        )

        print("Message reçu")  # Pour le débogage

        if message.attachments:
            attachment = message.attachments[0]
            image_url = attachment.url
            print(f"Image attachée : {image_url}")  # Pour le débogage
        elif message.content:
            image_url = message.content.strip().strip("<>")  # Discord wraps links as <url> to hide the preview
            print(f"Lien de l'image : {image_url}")  # Pour le débogage
            if not urlsplit(image_url).path.lower().endswith(IMAGE_EXTENSIONS):
                return await ctx.send("Veuillez envoyer une image ou un lien vers une image valide.")
        else:
            print("Aucune image ou lien trouvé")  # Pour le débogage
            return await ctx.send("Veuillez envoyer une image ou un lien vers une image valide.")

        # Améliore la qualité de l'image
        try:
            improved_image_bytes = await asyncio.to_thread(improve_image_quality, image_url)
            print("Image améliorée")  # Pour le débogage
        except Exception as e:
            print(f"Erreur lors de l'amélioration de l'image : {str(e)}")
            return await ctx.send("Une erreur s'est produite lors de l'amélioration de l'image.")

        # Envoie l'image améliorée
        try:
            await ctx.send("Amélioration de l'image ...")
            # Affichage de l'image en cas de besoin
            # await ctx.send(file=discord.File(BytesIO(improved_image_bytes), filename="improve_image.jpg"))
            print("Image envoyée")  # Pour le débogage
        except Exception as e:
            print(f"Erreur lors de l'envoi de l'image : {str(e)}")
            return await ctx.send("Une erreur s'est produite lors de l'envoi de l'image.")

        # Extrait le texte de l'image et l'affiche
        try:
            text = await asyncio.to_thread(extract_text_from_image, improved_image_bytes)
            print(f"Texte extrait : {text}")  # Pour le débogage
            await display_text(ctx, text)
        except Exception as e:
            print(f"Erreur lors de l'extraction du texte : {str(e)}")
            return await ctx.send("Une erreur s'est produite lors de l'extraction du texte.")

        try:
            await ctx.send("Generation de reponses en cours ...")
            markdown_content = await generate_ai_answer(text)
            print(f"Reponse generee : {markdown_content[:100]}")

        except Exception as e:
            print(f"Erreur lors de la génération avec l'IA : {str(e)}")
            return await ctx.send(
                "Erreur IA: aucun provider sans cle n'a repondu. Reessayez dans quelques minutes."
            )

        # Texte formaté pour Discord avec mise en forme
        chunks = split_into_chunks(markdown_content, DISCORD_CHAR_LIMIT)

        # Afficher ou traiter chaque morceau
        for index, chunk in enumerate(chunks, start=1):
            print(f"Bloc {index}:\n{chunk}\n{'-' * 50}")  # Imprime chaque bloc pour vérification
            embed = discord.Embed(description=f"\n{chunk}\n", color=0x00ff00)
            await ctx.send(embed=embed)

    except asyncio.TimeoutError:
        print("Timeout atteint")
        return await ctx.send("Vous n'avez pas envoyé d'image dans le délai imparti.")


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
        raise FileNotFoundError(f"Fichier de secrets introuvable: {secrets_path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{secrets_path} n'est pas un JSON valide : {exc}") from None
    if not isinstance(secrets, dict):
        raise ValueError(f"{secrets_path} doit contenir un objet JSON.")

    token = secrets.get("discord_bot_token")
    if not token:
        raise ValueError(f"Clé 'discord_bot_token' absente de {secrets_path}")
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
