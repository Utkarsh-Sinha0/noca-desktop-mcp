# Security Policy

## Security Guarantees
- **Loopback-only by default:** Binds `127.0.0.1` unless explicitly configured.
- **Pre-LLM DLP Redaction:** Redacts API keys, JWTs, SSNs, private keys, and Luhn-verified credit cards before data leaves the machine.
- **Password Pixel Blur:** Applies Gaussian blur over protected/password fields prior to screenshot encoding.
- **Prompt-Injection Fencing:** Strips BiDi control characters and fences untrusted UI text with per-session nonces.
- **Immutable Denylist:** Protects the host harness (OpenCode/Claude/Cursor/Windsurf/Zed) and password managers by default.
- **Tamper-Evident Audit Log:** Maintains a SHA-256 hash-chained rolling audit ring buffer and XSS-safe HTML trace export.

## Reporting a Vulnerability
Please report security issues privately via GitHub Security Advisories rather than public issues.
