# CameraPhone Protocol (CPP/1.0)

TCP 长度前缀二进制协议。Android 作为服务端监听端口；电脑端作为客户端连接。

## 传输

| 模式 | 说明 |
|------|------|
| USB | 电脑执行 `adb forward tcp:PORT tcp:PORT`，连接 `127.0.0.1:PORT` |
| 局域网 | 电脑连接手机 IP:PORT（同一 Wi-Fi/有线局域网） |

默认端口：`8888`

## 帧格式

```
+--------+--------+----------------+------------------+
| Magic  | Type   | Payload Length | Payload          |
| 4B     | 1B     | 4B big-endian  | N bytes          |
+--------+--------+----------------+------------------+
```

Magic：`0x43 0x50 0x48 0x53`（ASCII `CPHS`）

所有多字节整数均为**大端（big-endian）**。

## 消息类型

| Type | 方向 | 名称 | Payload |
|------|------|------|---------|
| 0x01 | C→S | HELLO | JSON `{"version":1,"client":"desktop","name":"..."}` |
| 0x02 | S→C | HELLO_ACK | JSON `{"version":1,"device":"...","cameras":[{"id":"BACK","label":"后置"},...]}` |
| 0x10 | C→S | START_STREAM | JSON 见下 |
| 0x11 | C→S | STOP_STREAM | 空 |
| 0x12 | S→C | STREAM_STATUS | JSON `{"ok":true,"width":..,"height":..,"fps":..,"codec":"MJPEG"}` 或 `{"ok":false,"error":"..."}` |
| 0x20 | S→C | VIDEO_FRAME | 见视频帧负载 |
| 0x30 | C↔S | PING | 8 字节时间戳（毫秒，大端） |
| 0x31 | C↔S | PONG | 原样回显 8 字节 |
| 0x40 | 双向 | ERROR | UTF-8 文本 |
| 0x50 | 双向 | LOG | UTF-8 文本 |
| 0x60 | 双向 | SETTINGS | JSON 画质/分辨率/摄像头等，用于双端同步 |

## START_STREAM JSON

```json
{
  "width": 1280,
  "height": 720,
  "fps": 30,
  "camera": "BACK",
  "codec": "MJPEG",
  "jpeg_quality": 80,
  "auto_adapt": true,
  "bitrate_kbps": 4000,
  "flash": false,
  "mirror": false
}
```

`codec`：`MJPEG`（默认，兼容性优先）。`bitrate_kbps` 为参考值，MJPEG 下由 quality/分辨率/帧率共同决定实际码率。

## VIDEO_FRAME 负载

```
+----------------+--------+--------+--------+----------------+
| pts_us (uint64)| width  | height | codec  | data           |
| 8B BE          | 2B BE  | 2B BE  | 1B     | rest           |
+----------------+--------+--------+--------+----------------+
```

codec：`0x00` = MJPEG（data 为完整 JPEG 字节流）

## 连接生命周期

1. 建立 TCP
2. 客户端发送 HELLO
3. 服务端回复 HELLO_ACK
4. 客户端发送 START_STREAM
5. 服务端校验权限/生命周期后回复 STREAM_STATUS（`ok:true` 才开始推流；失败回 `ok:false`）
6. 服务端在流开启后持续推送 VIDEO_FRAME
7. 相机异步绑定失败时，服务端额外发送 TYPE_ERROR
8. 任一侧断开即结束；服务端继续监听下一客户端

## 心跳

- 双方各自每 **3 秒** 发送 PING
- 收到 PING 必须回 PONG（原样 payload）
- **10 秒** 内未收到对端任何消息则断开连接
- 推流期间 VIDEO_FRAME 视为活跃数据，计入空闲计时

## 码率估算（MJPEG）

```
approx_kbps = width * height * fps * (0.04 + quality/100 * 0.20) / 1000
```

钳制到 200–40000 kbps。电脑端设置页与手机端设置页使用同一公式。

## 兼容性约定

- 单客户端；新连接可顶替旧连接
- 未知 Type 丢弃，不断开
- JSON 使用 UTF-8，无 BOM
- 所有多字节整数为大端
