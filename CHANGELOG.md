# Changelog

One section per version, newest first. Each version has a matching `vX.Y.Z` tag.

## Unreleased
### Added
- Docker files in `docker/`, moved from the docker-configs repository.

## 1.2.0 - 2027-01-01
### Added
- `start.sh` installs the bot, asks for the Discord token and starts it (#96).
### Changed
- The documentation is in English (#94).
- Python 3.13 is required by the updated dependencies (#95).

## 1.1.0 - 2026-12-04
### Added
- Unit tests and an example `secrets.json`.
### Changed
- g4f 9, Pillow 13 and OpenCV 5, with working AI providers (#85).
- The bot asks Discord for fewer permissions (#89).
### Fixed
- Dependencies install again: mpmath is pinned for sympy (#90).
### Security
- Image downloads are limited in size and time, and cannot reach private addresses (#89).

## 1.0.1 - 2026-10-28
- Maintenance release.

## 1.0.0 - 2026-10-28
- First release.
