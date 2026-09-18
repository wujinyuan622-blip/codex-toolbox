# Operations And Pitfalls

Read this before remote deployment, config generation, or validation.

## SSH Safety

Avoid repeated short SSH connections to the same relay. They can trigger `MaxStartups` or fail2ban and produce:

```text
Connection closed by ... port
```

Prefer combining work into one remote script and one connection. If rate-limited, stop for about 10 minutes. A single SSH returning `Permission denied` means the server is reachable again; immediate `Connection closed` means it is still limited.

For slow SSH banners, use longer timeouts such as `ConnectTimeout=120`. When available in the user's project, prefer:

- `ssh-cmd.exp`
- `ssh-cmd-slow.exp`
- `ssh-script.exp`
- `ssh-script-slow.exp`

On new machines, disable slow DNS lookups early by setting `UseDNS no` for sshd when appropriate.

## Safe Config Transfer

JSON often loses quotes when passed through shell, expect, SSH, or sqlite3 command strings. Use one of these methods:

1. Generate the file locally, base64 encode it, then run:

```bash
echo <B64> | base64 -d > /remote/path/config.json
```

2. Use a quoted heredoc over stdin:

```bash
cat > /remote/path/config.json << 'EOF'
...
EOF
```

For x-ui sqlite updates, use remote Python's `sqlite3` module. Do not build JSON into sqlite3 shell commands.

## Network Transfer

Large data transfers through tunnels may stall. Prefer base64 single-command pushes and short remote commands for overseas servers.

## Validation

Always validate application-layer egress:

```bash
curl -x socks5h://<user>:<pass>@<host>:<port> https://ipinfo.io/ip
curl -x socks5h://<user>:<pass>@<host>:<port> https://ipinfo.io/country
```

Open port checks such as `nc -z` only prove that a TCP socket accepts connections.

## Changing Relay IP

When the Hong Kong relay IP changes, keep landing resources, commercial proxy credentials, and UUIDs unchanged. Regenerate VMess links and QR codes with only the relay address changed. Landing VPS UFW can allow `443` from Anywhere; it does not need to restrict to the relay IP unless the user specifically wants that policy.

## Known Failure Causes

- Commercial proxy nesting: a Decodo residential exit trying to connect to Decodo gateway.
- Same-device IP conflict: the system tunnel server IP equals the application proxy IP, so clients bypass the tunnel for that IP and the plain SOCKS5 connection is reset.
- Wrong VMess transport: use TCP `none`; WebSocket through plain GOST TCP forwarding is unreliable here.
- Chained GOST forwards: independent destinations need independent `-L=tcp://:PORT/DEST:PORT` listeners, not multiple `-F` chained into one path.
- `apt upgrade` timeout: use `apt update` only in the automated provisioning path.
