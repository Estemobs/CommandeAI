# Contributing

Thank you for helping with CommandeAI!

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python commande_ai.py
```

## Checks before a PR

```bash
python -m compileall -q .
python -m pytest tests/
```

## Pull requests

1. Describe the problem you solved and test the `.devoir` command on a test server.
2. Keep the PR small and focused.
3. Reference the related issue in the description.

## License

This project is under the MIT license.
