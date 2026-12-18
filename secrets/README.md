# Local secrets

Put the downloaded GitHub App private key in this directory as `github-app.pem`. Set `GITHUB_PRIVATE_KEY_PATH=/run/keys/github-app.pem` in `.env` for Docker, or the corresponding local filesystem path when running a local worker. Files in this directory other than this README are ignored by Git and excluded from the Docker image.
