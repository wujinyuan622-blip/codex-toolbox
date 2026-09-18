---
name: deploy-proxy-network
description: Deploy ecommerce proxy networks using one Hong Kong relay plus mixed landing resources. Use when Codex needs to turn commercial SOCKS5 proxies, self-owned VPS landings, or full self-built VPS landings into HubStudio SOCKS5 entries, Shadowrocket VMess nodes, xray/gost service configs, QR codes, Excel handoff files, or operational validation steps for relay-backed proxy delivery.
---

# Deploy Proxy Network

## Overview

Use this skill to convert "landing resources + one Hong Kong relay" into usable HubStudio and Shadowrocket nodes with repeatable validation and handoff artifacts.

Always protect real credentials. Do not hard-code IPs, usernames, or passwords into the skill. Keep live secrets in the user's project files, usually `credentials.md`, and avoid committing them.

## First Steps

1. Identify the relay server: `<relay_ip> <ssh_port> <ssh_password>`.
2. Classify each landing resource:
   - Type A: commercial SOCKS5 proxy such as Decodo or purchased country proxies.
   - Type B: self-owned VPS used as stable daily VMess landing with freedom outbound.
   - Type C: self-owned VPS fully built as both GOST SOCKS5 and x-ui/xray VMess landing.
3. Ask for missing target country, intended client, and brand/source where it affects safety rules.
4. Read the relevant reference before generating configs or executing deployment:
   - Type A: `references/type-a-commercial-socks5.md`
   - Type B/C: `references/type-bc-self-owned-vps.md`
   - Delivery files: `references/deliverables.md`
   - SSH and quoting pitfalls: `references/operations.md`

## Non-Negotiable Rules

Load `references/operations.md` whenever running remote commands or preparing shell/expect scripts.

- Never route a commercial residential proxy through the same commercial brand's gateway.
- On the same device, the system tunnel server IP must not equal the HubStudio proxy IP.
- Validate application-layer egress with `curl -x ... https://ipinfo.io/ip` or `/country`; an open port alone is not enough.
- Validate the exit country for every line. For Decodo country locking, use username suffixes such as `-country-us` or `-country-gb` when required.
- Use UUIDv5 with namespace `a1b2c3d4-e5f6-7890-abcd-ef0123456789` and the node name, so regenerated VMess links keep stable UUIDs.

## Port Allocation

Preserve current live conventions and continue upward for new batches:

| Port range | Use |
| --- | --- |
| 10020 | Daily stable US VPS, Type B, VMess to VPS:443 |
| 10101-10105 | Mexico SOCKS5 to VMess, Type A |
| 20001-20014 | US Decodo to VMess, Type A |
| 30001-30005 | UK Decodo to VMess, Type A |
| 50000 | Hong Kong direct relay freedom outbound |
| New country/batch | Continue with a new range such as 40xxx or 60xxx and document it in delivery notes |

Historical ranges: `10001-10014` were old self-owned US VMess nodes and are stopped; `40xxx` was formerly HubStudio via relay SOCKS5 and is deprecated.

## Output Standard

Write final handoff artifacts under `output/交付_最终/` unless the user specifies another folder.

Create:

- `节点列表_*.xlsx`
- `二维码_Shadowrocket.zip`
- `HubStudio_SOCKS5直连.txt`
- Separate `二维码_xxx.png` and `VMess_xxx.txt` for special single nodes such as daily VPS or Hong Kong direct.

See `references/deliverables.md` for workbook sheets, VMess format, QR generation, and user instructions.
