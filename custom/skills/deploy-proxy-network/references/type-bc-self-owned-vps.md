# Type B/C: Self-Owned VPS Landings

Use for VPS resources controlled by the user. Type B is a daily stable VMess landing. Type C is a full self-built landing with both GOST SOCKS5 and x-ui/xray VMess.

## Type B: Daily Stable VPS Landing

Input:

```text
<vps_ip> <ssh_port> <ssh_password>
```

On the VPS:

1. Install xray.
2. Configure VMess TCP inbound on port `443`.
3. Use `freedom` outbound so egress is the VPS's own IP.
4. Create `xray-daily.service`.
5. Open port `443`.

On the Hong Kong relay:

1. Configure GOST TCP forwarding:

```bash
gost -L=tcp://:<relay_port>/<vps_ip>:443
```

2. Use the established daily port, usually `10020`, unless already allocated.
3. Create `gost-daily.service`.
4. Open the relay port in UFW.

Validate end-to-end by running a temporary xray client on the relay that connects to `127.0.0.1:<relay_port>`, exposes a local SOCKS port, and runs `curl` through that SOCKS port to confirm the exit IP and country.

## Type C: Full Self-Built VPS Landing

Input:

```text
<vps_ip> <ssh_port> <ssh_password>
```

On each landing VPS:

1. Run `apt update`; skip `apt upgrade` because it often times out.
2. Set `DEBIAN_FRONTEND=noninteractive`.
3. Enable BBR.
4. Install GOST v2.12.0.
5. Create `gost-socks5.service` with:

```bash
gost -L "socks5://<user>:<password>@:1080"
```

6. Install x-ui.
7. Write a VMess inbound on port `443` with TCP transport, `none`, and TLS off.
8. Write x-ui's sqlite database through remote Python `sqlite3`; do not pass JSON through shell-built sqlite3 commands.
9. Restart x-ui so xray loads the new inbound.
10. Open ports `22`, the SSH port, `1080`, `443`, and `2053`.
11. Validate xray process, listening port `443`, and application-layer SOCKS5 egress.

For relay access to Type B/C landings, use independent GOST TCP forward listeners. Do not combine multiple destinations using chained `-F`; multiple `-F` options create one chain rather than separate forwards.

## HubStudio And Shadowrocket

- HubStudio can connect directly to Type C's GOST SOCKS5 on port `1080`.
- Shadowrocket uses VMess through the relay, with the relay forwarding to the landing VPS port `443`.
- Type B is best for stable daily system tunneling, especially to avoid same-brand or same-IP conflicts with commercial proxy work.
