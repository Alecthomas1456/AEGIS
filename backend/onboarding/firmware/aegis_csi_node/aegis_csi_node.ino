/*
 * AEGIS WiFi CSI sensing node — ESP32-S3
 * ---------------------------------------
 * Captures WiFi Channel State Information (CSI), turns each packet into a
 * per-subcarrier amplitude vector, and streams it to the AEGIS backend over a
 * WebSocket. Credentials are baked in at flash time via the generated
 * secrets.h, so once flashed the board needs no computer — plug it into any USB
 * charger and it reconnects to your WiFi and resumes streaming.
 *
 * Stability notes (this rev):
 *  - WiFi power-save is DISABLED. With modem sleep on, the radio naps between
 *    packets, which both starves CSI and drops the TCP/WebSocket — that caused
 *    the "connects then disconnects after ~1s" behaviour.
 *  - The CSI callback runs in the WiFi task; it now does the bare minimum
 *    (memcpy the raw bytes + set a flag). Amplitude math happens in loop().
 *  - Modest rates (10 Hz send / ping) so nothing gets starved.
 *  - Full auto-reconnect for both WiFi and the WebSocket, with Serial logs you
 *    can watch over USB if anything misbehaves.
 *
 * Tested target: arduino-esp32 core 2.0.x. External lib: ArduinoWebsockets.
 */

#include <WiFi.h>
#include <ESPmDNS.h>
#include <ArduinoWebsockets.h>
#include "esp_wifi.h"
#include "ping/ping_sock.h"
#include "lwip/inet.h"

#include "secrets.h"

using namespace websockets;

#ifndef AEGIS_FW_VERSION
#define AEGIS_FW_VERSION "esp32s3-1.7"
#endif

static const int MAX_SC = 64;
static const int RAW_MAX = 512;

// On-board RGB status LED (WS2812). The ESP32-S3-DevKitC-1 wires it to GPIO48
// (v1.0) or GPIO38 (v1.1); cheap clones vary. We drive BOTH — the unwired pin
// is a harmless no-op — so the status colour shows regardless of board rev.
//   blue pulse = booting / joining WiFi   cyan = WiFi ok, linking
//   GREEN = connected + streaming (good!) orange = WiFi ok but no AEGIS
//   RED = can't join WiFi
static const int LED_PIN_A = 48;
static const int LED_PIN_B = 38;
void set_led(uint8_t r, uint8_t g, uint8_t b) {
  neopixelWrite(LED_PIN_A, r, g, b);
  neopixelWrite(LED_PIN_B, r, g, b);
}

// Raw CSI handed from the callback to loop() (kept tiny + lock-free-ish).
static volatile int  g_raw_len = 0;
static int8_t        g_raw[RAW_MAX];
static volatile int  g_rssi = 0;
static volatile uint32_t g_seq = 0;
static volatile bool g_have = false;

WebsocketsClient ws;
bool ws_connected = false;
// Resolved AEGIS endpoint. Defaults to the IP baked in at flash time, but mDNS
// discovery overrides it with the backend's CURRENT address — so if the Mac's
// IP changes (mesh/DHCP), the board re-finds AEGIS instead of going dark.
String g_host = AEGIS_HOST;
String g_port = AEGIS_PORT;
bool mdns_started = false;
uint32_t last_send_ms = 0;
uint32_t last_beat_ms = 0;
uint32_t last_ws_try_ms = 0;
uint32_t last_alive_ms = 0;
uint32_t last_ws_ok_ms = 0;     // last time we had a live AEGIS link
esp_ping_handle_t ping_handle = nullptr;
String ws_msg;  // reused buffer to avoid per-send heap churn

// CSI callback — WiFi task context. Keep it MINIMAL: copy raw bytes + flag.
void csi_cb(void *ctx, wifi_csi_info_t *info) {
  if (!info || !info->buf || info->len <= 0) return;
  int len = info->len;
  if (len > RAW_MAX) len = RAW_MAX;
  memcpy(g_raw, info->buf, len);
  g_raw_len = len;
  g_rssi = info->rx_ctrl.rssi;
  g_seq++;
  g_have = true;
}

// Promiscuous sniff callback. We don't need its payload — enabling
// promiscuous mode is what makes the radio RECEIVE the AP's beacon frames
// (~10/sec, always present), and every received frame triggers the CSI
// callback. This is how RuView gets steady CSI with no dependence on ping
// replies (home routers rate-limit pings, which is why CSI was drying up).
void promisc_cb(void *buf, wifi_promiscuous_pkt_type_t type) {
  (void)buf; (void)type;
}

void enable_csi() {
  wifi_csi_config_t csi_config = {};
  csi_config.lltf_en = true;
  csi_config.htltf_en = true;
  csi_config.stbc_htltf2_en = true;
  csi_config.ltf_merge_en = true;
  csi_config.channel_filter_en = true;
  csi_config.manu_scale = false;
  csi_config.shift = false;
  esp_wifi_set_csi_config(&csi_config);
  esp_wifi_set_csi_rx_cb(&csi_cb, nullptr);
  esp_wifi_set_csi(true);

  // Sniff management frames (beacons) so CSI fires continuously from the AP's
  // beacons — the reliable, traffic-independent CSI source.
  wifi_promiscuous_filter_t filt = {};
  filt.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT;
  esp_wifi_set_promiscuous_filter(&filt);
  esp_wifi_set_promiscuous_rx_cb(&promisc_cb);
  esp_wifi_set_promiscuous(true);
  Serial.println("[AEGIS] CSI + beacon sniffing enabled");
}

// Gentle, steady traffic so the radio keeps receiving frames (CSI is captured
// on received packets). 10 Hz is plenty and easy on everything.
void start_ping() {
  if (ping_handle) { esp_ping_delete_session(ping_handle); ping_handle = nullptr; }
  ip_addr_t target;
  IPAddress gw = WiFi.gatewayIP();
  ipaddr_aton(gw.toString().c_str(), &target);
  esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
  cfg.target_addr = target;
  cfg.count = ESP_PING_COUNT_INFINITE;
  cfg.interval_ms = 100;          // 10 Hz
  cfg.task_stack_size = 4096;
  esp_ping_callbacks_t cbs = {};
  if (esp_ping_new_session(&cfg, &cbs, &ping_handle) == ESP_OK) {
    esp_ping_start(ping_handle);
    Serial.println("[AEGIS] gateway ping started");
  }
}

void on_ws_event(WebsocketsEvent ev, String) {
  if (ev == WebsocketsEvent::ConnectionOpened) {
    ws_connected = true;
    last_ws_ok_ms = millis();
    set_led(0, 140, 0);           // bright GREEN — connected + streaming
    Serial.println("[AEGIS] WS connected");
  } else if (ev == WebsocketsEvent::ConnectionClosed) {
    ws_connected = false;
    set_led(40, 18, 0);           // orange — WiFi ok, AEGIS link down
    Serial.println("[AEGIS] WS closed");
  }
}

// Ask the network where AEGIS is, via mDNS (the backend advertises
// _aegis-csi._tcp). Updates g_host/g_port if found; otherwise keeps the
// baked-in IP as a fallback. Cheap, so we run it before each connect attempt.
void discover_aegis() {
  if (!mdns_started) {
    mdns_started = MDNS.begin(("aegis-" AEGIS_NODE_ID));
  }
  int n = MDNS.queryService("aegis-csi", "tcp");
  if (n > 0) {
    g_host = MDNS.IP(0).toString();
    g_port = String(MDNS.port(0));
    Serial.print("[AEGIS] discovered AEGIS at "); Serial.print(g_host);
    Serial.print(":"); Serial.println(g_port);
  } else {
    g_host = AEGIS_HOST;
    g_port = AEGIS_PORT;
    Serial.println("[AEGIS] mDNS found nothing — using baked-in IP");
  }
}

bool connect_ws() {
  discover_aegis();
  String url = String("ws://") + g_host + ":" + g_port +
               "/ws/sensor-ingest?node=" + AEGIS_NODE_ID + "&token=" + AEGIS_TOKEN;
  Serial.print("[AEGIS] WS connect -> "); Serial.println(url);
  ws.onEvent(on_ws_event);
  // The server streams tiny "tick" frames down to us at ~20 Hz so the radio
  // keeps RECEIVING packets (that's what generates CSI). We don't need their
  // contents — just consume them so the socket buffer stays clean.
  ws.onMessage([](WebsocketsMessage) {});
  return ws.connect(url);
}

void connect_wifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                 // critical: no modem sleep
  WiFi.begin(AEGIS_SSID, AEGIS_PASS);
  Serial.print("[AEGIS] joining WiFi "); Serial.println(AEGIS_SSID);
  uint32_t t0 = millis();
  bool on = false;
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(250);
    on = !on;
    set_led(0, 0, on ? 50 : 6);         // blue pulse while joining WiFi
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    set_led(0, 30, 30);                 // cyan — WiFi ok, linking to AEGIS
    esp_wifi_set_ps(WIFI_PS_NONE);      // belt-and-suspenders: PS off
    // Cap TX power a notch (17 dBm). WiFi transmit is the biggest current
    // spike; on a weak USB charger full power can brown the board out (shows
    // only a red LED, never connects). 17 dBm keeps plenty of home range.
    WiFi.setTxPower(WIFI_POWER_17dBm);
    Serial.print("[AEGIS] WiFi ok ip="); Serial.println(WiFi.localIP());
  } else {
    set_led(60, 0, 0);                  // RED — couldn't join WiFi
    Serial.println("[AEGIS] WiFi join failed (will retry)");
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("[AEGIS] CSI node boot: " AEGIS_NODE_ID " fw=" AEGIS_FW_VERSION);
  set_led(0, 0, 50);                    // blue — booting
  ws_msg.reserve(900);
  last_ws_ok_ms = millis();             // grace period before self-heal reboot
  connect_wifi();
  if (WiFi.status() == WL_CONNECTED) {
    enable_csi();
    start_ping();
    connect_ws();
  }
}

void send_csi() {
  if (!g_have) return;
  // Snapshot the raw buffer (brief, no heavy work in the callback).
  int len, rssi; uint32_t seq;
  static int8_t raw[RAW_MAX];
  noInterrupts();
  len = g_raw_len; rssi = g_rssi; seq = g_seq;
  if (len > RAW_MAX) len = RAW_MAX;
  memcpy(raw, g_raw, len);
  g_have = false;
  interrupts();
  if (len < 2) return;

  int pairs = len / 2;
  if (pairs > MAX_SC) pairs = MAX_SC;

  ws_msg = "{\"type\":\"csi\",\"seq\":";
  ws_msg += seq;
  ws_msg += ",\"ts\":";
  ws_msg += (uint32_t)millis();
  ws_msg += ",\"rssi\":";
  ws_msg += rssi;
  ws_msg += ",\"amp\":[";
  for (int i = 0; i < pairs; i++) {
    int im = raw[2 * i];
    int re = raw[2 * i + 1];
    float a = sqrtf((float)(re * re + im * im));
    if (i) ws_msg += ',';
    ws_msg += (int)(a + 0.5f);   // integer amplitude is plenty for the DSP
  }
  ws_msg += "]}";
  ws.send(ws_msg);
}

void send_heartbeat() {
  ws_msg = "{\"type\":\"status\",\"node\":\"" AEGIS_NODE_ID
           "\",\"fw\":\"" AEGIS_FW_VERSION "\",\"uptime\":";
  ws_msg += (uint32_t)(millis() / 1000);
  ws_msg += ",\"heap\":";
  ws_msg += (uint32_t)ESP.getFreeHeap();
  ws_msg += ",\"rssi\":";
  ws_msg += WiFi.RSSI();
  ws_msg += "}";
  ws.send(ws_msg);
}

void loop() {
  // Keep WiFi up.
  if (WiFi.status() != WL_CONNECTED) {
    ws_connected = false;
    connect_wifi();
    if (WiFi.status() == WL_CONNECTED) { enable_csi(); start_ping(); }
    delay(500);
    return;
  }
  // Keep the WS up (throttled retry).
  if (!ws_connected && millis() - last_ws_try_ms > 2000) {
    last_ws_try_ms = millis();
    connect_ws();
  }
  ws.poll();

  // Self-heal: if WiFi is up but we can't reach AEGIS for 45s (stuck "orange"
  // — wedged network stack, AEGIS app was restarted, IP changed, etc.), reboot
  // and start clean. On the next boot it re-joins WiFi and reconnects on its
  // own, so the user never has to touch the board to recover.
  if (WiFi.status() == WL_CONNECTED && !ws_connected &&
      millis() - last_ws_ok_ms > 45000) {
    Serial.println("[AEGIS] no AEGIS link for 45s — self-healing reboot");
    delay(150);
    ESP.restart();
  }

  uint32_t now = millis();
  if (ws_connected && now - last_send_ms >= 100) {   // ~10 Hz
    last_send_ms = now;
    send_csi();
  }
  if (ws_connected && now - last_beat_ms >= 5000) {
    last_beat_ms = now;
    send_heartbeat();
  }
  // Heartbeat to the USB serial monitor so the user can confirm it's alive.
  if (now - last_alive_ms >= 5000) {
    last_alive_ms = now;
    // csi=<seq> shows whether CSI frames are being captured (should climb fast
    // when WiFi traffic flows). If it's stuck, CSI capture isn't firing.
    Serial.printf("[AEGIS] alive uptime=%lus wifi=%d ws=%d csi=%lu heap=%u rssi=%d\n",
                  now / 1000, WiFi.status() == WL_CONNECTED, ws_connected,
                  (unsigned long)g_seq, (unsigned)ESP.getFreeHeap(), (int)WiFi.RSSI());
  }
  delay(5);
}
