# Type A: Commercial SOCKS5 Proxies

Use for commercial residential or purchased SOCKS5 resources such as Decodo, Mexico finished SOCKS5, or similar providers.

## Input

Accept one proxy per line, colon-separated. Normalize full-width punctuation before parsing.

```text
isp.decodo.com:10001:<account>:<password>
<proxy_host>:6011:<account>:<password>
```

Also determine:

- Target exit country.
- Intended use: HubStudio, Shadowrocket, or both.
- Provider/brand, because same-brand nesting is forbidden.

## HubStudio

Configure HubStudio to connect directly to the commercial SOCKS5 proxy.

- Proxy type: SOCKS5, not HTTP, unless the source file explicitly says otherwise.
- Host, port, account, password: use the source values after country-lock adjustments.
- For Decodo country locking, modify only the username:
  - United States: `user-<account>-country-us`
  - United Kingdom: `user-<account>-country-gb`
  - Password stays unchanged.

Before handing off HubStudio nodes, remind the user that their system tunnel must use a different source/brand and a different server IP from the HubStudio proxy.

## Shadowrocket Through Relay

On the Hong Kong relay, run xray with one VMess inbound per commercial proxy and a SOCKS outbound pointed at the commercial proxy.

For each proxy:

1. Assign the next relay port from the matching range in `SKILL.md`.
2. Generate a deterministic UUIDv5 from namespace `a1b2c3d4-e5f6-7890-abcd-ef0123456789` and the node name.
3. Build xray config:
   - `vmess` inbound on the relay port.
   - `socks` outbound to `<proxy_host>:<proxy_port>` with username/password.
   - Routing rule from the inbound tag to the matching outbound tag.
4. Push the config safely with base64 decode or a quoted heredoc. Do not shell-concatenate JSON with unescaped quotes.
5. Run `xray run -test -config <config_path>`.
6. Create `xray-<region>.service`, enable and start it.
7. Open the relay inbound port range in UFW.
8. Validate every commercial proxy from the relay:

```bash
curl -x socks5h://<account>:<password>@<host>:<port> https://ipinfo.io/country
curl -x socks5h://<account>:<password>@<host>:<port> https://ipinfo.io/ip
```

Generate Shadowrocket VMess links with address equal to the Hong Kong relay IP, the assigned relay port, TCP transport, no TLS.

## Failure Signals

- Port check succeeds but `curl -x` fails: the proxy is not usable at application layer.
- Expected US proxy returns another country: apply provider-specific country lock and retest.
- HubStudio fails when a system tunnel is active: check for same IP or same-brand commercial nesting.
