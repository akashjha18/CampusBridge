# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in CampusBridge, please report it privately to the repository owner (via GitHub Security Advisories) rather than opening a public issue.

## Built-in Protections

- CSRF protection (`Flask-WTF`) and rate limiting (`Flask-Limiter`) on auth and upload routes.
- Session invalidation via `session_version` on password changes.
- Upload path-traversal protection in `uploads.py`.
- Default browser security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`).

## Production Deployment Checklist

- Set a strong random `SECRET_KEY`.
- Set `COOKIE_SECURE=1` behind HTTPS.
- Configure `DB_SSL_CA` for remote MySQL connections.
- Never commit `.env` files or uploaded user files.
