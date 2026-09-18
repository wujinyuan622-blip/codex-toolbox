# Deliverables

Place final delivery files in `output/交付_最终/` unless the user asks for another directory.

## Workbook

Create `节点列表_*.xlsx` with these sheets:

1. `HubStudio 直连(SOCKS5)`
   - 节点
   - 类型
   - 主机
   - 端口
   - 账号
   - 密码
   - 出口国
2. `Shadowrocket(VMess)`
   - 节点
   - 协议
   - 地址(中转)
   - 端口
   - UUID
   - 传输(TCP)
   - TLS(关)
   - 出口国
3. `使用说明`
   - HubStudio setup steps.
   - Shadowrocket import steps.
   - Reminders that the system tunnel must not use the same commercial brand or same IP as HubStudio's application proxy.

## HubStudio Text File

Create `HubStudio_SOCKS5直连.txt` with one line per direct SOCKS5 proxy:

```text
host:port:account:password
```

## VMess Links

Use this JSON shape, then base64 encode the JSON and prefix with `vmess://`:

```json
{"v":"2","ps":"节点名","add":"中转IP","port":"中转端口","id":"UUID","aid":"0","scy":"auto","net":"tcp","type":"none","host":"","path":"","tls":""}
```

Rules:

- `add` is the Hong Kong relay IP.
- `port` is the assigned relay inbound or forward port.
- Transport is TCP.
- TLS is off.
- UUID is UUIDv5 from namespace `a1b2c3d4-e5f6-7890-abcd-ef0123456789` and node name.

## QR Codes

Generate one PNG QR code per Shadowrocket VMess node and zip them as `二维码_Shadowrocket.zip`.

For special single nodes such as daily VPS or Hong Kong direct, create both:

- `二维码_xxx.png`
- `VMess_xxx.txt`

## Final Notes

Document any newly allocated country or batch port range in the workbook usage notes. Include validation status when available: exit IP, exit country, and whether the test was run from the relay or from the client side.
