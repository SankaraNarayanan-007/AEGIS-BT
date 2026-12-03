// =====================================================================
// VoltGuard ESP32 <-> JBD BMS bridge  -  FIRMWARE v2
// Changes vs v1 (see README, "Firmware v2"):
//  * protection bitmask read from bytes 20-21 (v1 read the balance bitmask -> false faults)
//  * JBD checksum verified; corrupt frames are dropped and counted, never published
//  * no invented temperature: if the BMS reports no NTC probes the field is omitted
//  * payload adds deviceId, batteryId, fw, seq, ts (NTP), cells, ntc[], protection (raw)
//    and keeps every v1 key, so the v1 website/backends keep working
//  * device-specific topics, MQTT username/password, optional TLS, last-will "offline"
//  * publish failures and truncated payloads are reported on Serial, never hidden
// NOT compiled in CI: build it in the Arduino IDE (ESP32 core 2.x/3.x). The frame parser in
// jbd_parser.h IS unit-tested on a PC (see firmware/test_jbd_parser.cpp).
// =====================================================================
#include <WiFi.h>
#include <time.h>

#define VG_USE_TLS 0     // 1 = TLS (use port 8883 + set VG_ROOT_CA below). Strongly recommended off-LAN.
#if VG_USE_TLS
#include <WiFiClientSecure.h>
#endif

// PubSubClient defaults to a 256-byte packet limit; must be set BEFORE the include.
#define MQTT_MAX_PACKET_SIZE 1024
#include <PubSubClient.h>
#include <BLEDevice.h>
#include <BLEUtils.h>
#include <BLEScan.h>
#include <BLEClient.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "jbd_parser.h"

// ===============================================================
// OLED DISPLAY CONFIG (128x64 I2C SSD1306 — standard ESP32 module)
// If your board uses a different display (SH1106, different size,
// SPI instead of I2C), this section is where to change it.
// Default I2C pins on most ESP32 dev boards: SDA=21, SCL=22.
// ===============================================================
#define OLED_WIDTH   128
#define OLED_HEIGHT  64
#define OLED_RESET   -1     // no dedicated reset pin
#define OLED_I2C_ADDR 0x3C  // most common address; some boards use 0x3D
Adafruit_SSD1306 oledDisplay(OLED_WIDTH, OLED_HEIGHT, &Wire, OLED_RESET);
bool oledReady = false;

// Same threshold values used by the VoltGuard dashboard (script.js), so the
// OLED's NORMAL/WARNING/DANGER classification always matches the web UI.
#define OLED_TEMP_WARN    40.0f
#define OLED_TEMP_DANGER  50.0f
#define OLED_SOC_LOW      20
#define OLED_SOC_CRITICAL 8


// ===============================================================
// CONFIGURATION  (never commit real credentials to a public repository)
// ===============================================================
const char* ssid     = "";            // Wi-Fi SSID
const char* password = "";            // Wi-Fi password

// Must match the Device ID you register in the VoltGuard web app (Devices page).
#define VG_DEVICE_ID   "esp32-bms-01"
#define VG_BATTERY_ID  "pack-1"        // free-text label stored with each reading
#define VG_FW_VERSION  "2.0.0"

const char* mqtt_server = "192.168.1.10";  // your broker (local Mosquitto, or HiveMQ Cloud host)
const int   mqtt_port   = 1883;            // 8883 when VG_USE_TLS=1
const char* mqtt_user   = "";              // per-device broker credentials
const char* mqtt_pass   = "";
#define VG_TOPIC_PREFIX "voltguard"        // use "voltguard-test" for test devices
#define PUBLISH_LEGACY_TOPIC 0             // 1 = also publish to old shared topic voltguard/telemetry/data
const char* legacy_topic = "voltguard/telemetry/data";

#if VG_USE_TLS
const char* VG_ROOT_CA = R"EOF(
-----BEGIN CERTIFICATE-----
PASTE THE BROKER'S ROOT CA CERTIFICATE HERE
-----END CERTIFICATE-----
)EOF";
#endif

static std::string bmsMacAddress = "A5:C2:39:4C:5D:44";   // your JBD BMS BLE address
static BLEUUID serviceUUID("0000ff00-0000-1000-8000-00805f9b34fb");
static BLEUUID rxCharUUID ("0000ff01-0000-1000-8000-00805f9b34fb");
static BLEUUID txCharUUID ("0000ff02-0000-1000-8000-00805f9b34fb");
uint8_t readStatusCmd[] = {0xDD, 0xA5, 0x03, 0x00, 0xFF, 0xFD, 0x77};
#define VOLTGUARD_DEBUG_RAW_BLE 0

// ===============================================================
// GLOBAL STATE
// ===============================================================
#if VG_USE_TLS
WiFiClientSecure espClient;
#else
WiFiClient espClient;
#endif
PubSubClient mqttClient(espClient);
String topicTelemetry, topicStatus;

static BLERemoteCharacteristic* pRxCharacteristic = nullptr;
static BLERemoteCharacteristic* pTxCharacteristic = nullptr;
static BLEClient* pBLEClient = nullptr;
static volatile boolean bleConnected = false;

class VoltGuardClientCallback : public BLEClientCallbacks {
  void onConnect(BLEClient* pclient) {}
  void onDisconnect(BLEClient* pclient) {
    Serial.println("[BLE] Link to BMS dropped - will attempt to reconnect.");
    bleConnected = false;
  }
};

unsigned long lastWiFiReconnect = 0, lastBLEReconnect = 0, lastBMSPoll = 0, lastRxByteMs = 0;
uint8_t bmsBuffer[160];
size_t bmsBufferIdx = 0;
uint32_t telemetrySeq = 0, badFrames = 0, publishFailures = 0;

// ===============================================================
// WI-FI & MQTT MANAGEMENT
// ===============================================================
void setupWiFi() {
  delay(10);
  Serial.println();
  Serial.print("[Wi-Fi] Connecting to SSID: ");
  Serial.println(ssid);

  WiFi.setAutoReconnect(false);
  WiFi.disconnect(true); 
  delay(100);

  WiFi.mode(WIFI_STA);
  WiFi.begin(ssid, password);
  WiFi.setAutoReconnect(true);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 20) {
    delay(500);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\n[Wi-Fi] Connected successfully!");
    Serial.print("[Wi-Fi] ESP32 IP Address: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("\n[Wi-Fi] Warning: Connection timeout. Retrying in main loop.");
  }
}

// ===============================================================
// MQTT (device-specific topics, credentials, last-will)
// ===============================================================
void reconnectMQTT() {
  if (mqttClient.connected()) return;
  Serial.print("[MQTT] Connecting to "); Serial.print(mqtt_server); Serial.print("...");
  String clientId = String("vg-") + VG_DEVICE_ID + "-" + String((uint32_t)esp_random(), HEX);
  bool ok = (mqtt_user[0] != 0)
      ? mqttClient.connect(clientId.c_str(), mqtt_user, mqtt_pass, topicStatus.c_str(), 1, true, "offline")
      : mqttClient.connect(clientId.c_str(), nullptr, nullptr, topicStatus.c_str(), 1, true, "offline");
  if (ok) {
    Serial.println(" connected!");
    mqttClient.publish(topicStatus.c_str(), "online", true);   // retained birth message
  } else {
    Serial.print(" failed, rc="); Serial.print(mqttClient.state()); Serial.println(" (will retry)");
  }
}

// ===============================================================
// OLED UPDATE — always called with the same parsed values that are
// sent over MQTT, so the display and the dashboard can never disagree.
// Layout mirrors the web dashboard: header, battery icon, a 2x2 stat
// grid (Volt/Temp/SOC/Current), and a status strip that inverts solid
// for WARNING/DANGER — same thresholds as script.js on the dashboard.
// ===============================================================
void updateOLED(float voltage, float temperature, int soc, float current, const String &statusStr) {
  if (!oledReady) return;

  // Classify status the same way the dashboard does, so the OLED
  // banner and the web status banner always agree.
  bool isProtection = statusStr.startsWith("PROTECTION");
  int level = 0; // 0 = normal, 1 = warning, 2 = danger
  if (isProtection || temperature > OLED_TEMP_DANGER || soc <= OLED_SOC_CRITICAL) {
    level = 2;
  } else if (temperature > OLED_TEMP_WARN || soc <= OLED_SOC_LOW) {
    level = 1;
  }

  oledDisplay.clearDisplay();
  oledDisplay.setTextColor(SSD1306_WHITE);

  // --- Header bar ---
  oledDisplay.setTextSize(1);
  oledDisplay.setCursor(0, 0);
  oledDisplay.print("VoltGuard AI");

  // Small battery icon top-right, filled proportional to SOC.
  const int battX = 100, battY = 0, battW = 22, battH = 8;
  oledDisplay.drawRect(battX, battY, battW, battH, SSD1306_WHITE);
  oledDisplay.fillRect(battX + battW, battY + 2, 2, battH - 4, SSD1306_WHITE); // terminal nub
  int fillW = (int)((battW - 2) * (constrain(soc, 0, 100) / 100.0f));
  if (fillW > 0) oledDisplay.fillRect(battX + 1, battY + 1, fillW, battH - 2, SSD1306_WHITE);

  oledDisplay.drawLine(0, 10, 127, 10, SSD1306_WHITE);

  // --- 2x2 stat grid ---
  oledDisplay.setCursor(0, 15);
  oledDisplay.print("VOLT");
  oledDisplay.setCursor(0, 24);
  oledDisplay.print(voltage, 2);
  oledDisplay.print("V");

  oledDisplay.setCursor(66, 15);
  oledDisplay.print("TEMP");
  oledDisplay.setCursor(66, 24);
  if (isnan(temperature)) {
    oledDisplay.print("--");           // no NTC reported: show nothing rather than an invented value
  } else {
    oledDisplay.print(temperature, 1);
    oledDisplay.print((char)247);      // degree symbol
    oledDisplay.print("C");
  }

  oledDisplay.setCursor(0, 36);
  oledDisplay.print("SOC");
  oledDisplay.setCursor(0, 45);
  oledDisplay.print(soc);
  oledDisplay.print("%");

  oledDisplay.setCursor(66, 36);
  oledDisplay.print("CURR");
  oledDisplay.setCursor(66, 45);
  oledDisplay.print(current, 2);
  oledDisplay.print("A");

  oledDisplay.drawLine(64, 12, 64, 52, SSD1306_WHITE); // vertical divider
  oledDisplay.drawLine(0, 53, 127, 53, SSD1306_WHITE);

  // --- Status strip (inverted fill for WARNING/DANGER) ---
  const char* statusLabel = (level == 2) ? "DANGER" : (level == 1) ? "WARNING" : "NORMAL";
  if (level > 0) {
    oledDisplay.fillRect(0, 55, 128, 9, SSD1306_WHITE);
    oledDisplay.setTextColor(SSD1306_BLACK);
  } else {
    oledDisplay.setTextColor(SSD1306_WHITE);
  }
  // Center the status text roughly (6px per char at size 1)
  int textW = strlen(statusLabel) * 6;
  oledDisplay.setCursor((128 - textW) / 2, 56);
  oledDisplay.print(statusLabel);

  oledDisplay.display();
}

// ===============================================================
// BLE NOTIFICATION CALLBACK: reassemble fragments, verify, parse, publish
// ===============================================================
static bool append(char* buf, size_t cap, size_t& n, const char* fmt, ...) __attribute__((format(printf, 4, 5)));
static bool append(char* buf, size_t cap, size_t& n, const char* fmt, ...) {
  va_list ap; va_start(ap, fmt);
  int w = vsnprintf(buf + n, cap - n, fmt, ap);
  va_end(ap);
  if (w < 0 || (size_t)w >= cap - n) return false;   // would truncate -> caller must not publish
  n += w;
  return true;
}

static bool buildPayload(char* p, size_t cap, const JbdBasicInfo& b, float temperature, bool haveTemp,
                         const char* statusStr, bool balanceActive) {
  size_t n = 0;
  time_t now = time(nullptr);
  bool ok = append(p, cap, n, "{\"deviceId\":\"%s\",\"batteryId\":\"%s\",\"fw\":\"%s\",\"seq\":%lu",
                   VG_DEVICE_ID, VG_BATTERY_ID, VG_FW_VERSION, (unsigned long)telemetrySeq);
  if (ok && now > 1700000000) ok = append(p, cap, n, ",\"ts\":%lld", (long long)now);   // only if NTP synced
  ok = ok && append(p, cap, n, ",\"voltage\":%.2f", b.voltage_v);
  if (ok && haveTemp) ok = append(p, cap, n, ",\"temperature\":%.1f", temperature);       // omitted if no NTC
  ok = ok && append(p, cap, n, ",\"soc\":%d,\"current\":%.2f,\"cycles\":%u,\"capacityAh\":%.2f,\"nominalCapacityAh\":%.2f",
                    b.soc, b.current_a, b.cycles, b.residual_ah, b.nominal_ah);
  ok = ok && append(p, cap, n, ",\"cells\":%u,\"chgMos\":%s,\"disMos\":%s,\"balState\":%s,\"protection\":%u,\"status\":\"%s\"",
                    b.cells, b.chg_mos ? "true" : "false", b.dis_mos ? "true" : "false",
                    balanceActive ? "true" : "false", b.protection, statusStr);
  if (ok && b.num_ntc > 0) {
    ok = append(p, cap, n, ",\"ntc\":[");
    for (uint8_t i = 0; ok && i < b.num_ntc; i++) ok = append(p, cap, n, "%s%.1f", i ? "," : "", b.ntc_c[i]);
    ok = ok && append(p, cap, n, "]");
  }
  return ok && append(p, cap, n, "}");
}

static void bmsNotifyCallback(BLERemoteCharacteristic* chr, uint8_t* pData, size_t length, bool isNotify) {
#if VOLTGUARD_DEBUG_RAW_BLE
  Serial.printf("[RAW BLE] len=%u: ", (unsigned)length);
  for (size_t i = 0; i < length; i++) Serial.printf("%02X ", pData[i]);
  Serial.println();
#endif
  // A stale partial frame (no bytes for >500 ms) is discarded here, not from loop(), so the
  // buffer is only ever touched by this callback.
  unsigned long nowMs = millis();
  if (bmsBufferIdx && nowMs - lastRxByteMs > 500) bmsBufferIdx = 0;
  lastRxByteMs = nowMs;
  for (size_t i = 0; i < length && bmsBufferIdx < sizeof(bmsBuffer); i++) bmsBuffer[bmsBufferIdx++] = pData[i];

  int expected = jbd_expected_len(bmsBuffer, bmsBufferIdx);
  if (expected == 0) return;                                   // header not complete yet
  if (expected < 0 || (size_t)expected > sizeof(bmsBuffer)) { bmsBufferIdx = 0; return; }   // resync
  if (bmsBufferIdx < (size_t)expected) return;                 // wait for the rest of the frame

  JbdBasicInfo b;
  bool good = jbd_parse_basic_info(bmsBuffer, expected, b);    // length + end byte + CHECKSUM verified
  bmsBufferIdx = 0;
  if (!good) { badFrames++; Serial.printf("[BMS] Invalid/corrupt frame dropped (total %lu)\n", (unsigned long)badFrames); return; }

  bool haveTemp = b.num_ntc > 0;
  float temperature = NAN;
  if (haveTemp) { float s = 0; for (uint8_t i = 0; i < b.num_ntc; i++) s += b.ntc_c[i]; temperature = s / b.num_ntc; }
  bool balanceActive = (b.balance_lo != 0) || (b.balance_hi != 0);

  char statusStr[96];
  if (!jbd_status_string(b.protection, statusStr, sizeof statusStr)) strcpy(statusStr, "PROTECTION:MULTIPLE");
  updateOLED(b.voltage_v, temperature, b.soc, b.current_a, String(statusStr));

  telemetrySeq++;
  char payload[768];
  if (!buildPayload(payload, sizeof payload, b, temperature, haveTemp, statusStr, balanceActive)) {
    Serial.println("[MQTT] Payload would be truncated - NOT published (increase buffer).");
    return;
  }
  Serial.print("[Parsed BMS Payload] "); Serial.println(payload);

  if (!mqttClient.connected()) { Serial.println("[MQTT] Disconnected - telemetry not sent."); return; }
  bool pub = mqttClient.publish(topicTelemetry.c_str(), payload);
#if PUBLISH_LEGACY_TOPIC
  pub = mqttClient.publish(legacy_topic, payload) && pub;
#endif
  if (!pub) { publishFailures++; Serial.printf("[MQTT] Publish FAILED (len=%u, failures=%lu)\n", (unsigned)strlen(payload), (unsigned long)publishFailures); }
}

// ===============================================================
// BLE BMS CONNECTION LOGIC
// ===============================================================
bool connectToBMS() {
  Serial.print("[BLE] Connecting to BMS MAC: ");
  Serial.println(bmsMacAddress.c_str());

  BLEAddress pAddress(bmsMacAddress.c_str());

  // Reuse a single BLEClient instance across reconnect attempts instead of
  // creating a new one every 5 seconds (avoids leaking heap over time).
  if (pBLEClient == nullptr) {
    pBLEClient = BLEDevice::createClient();
    pBLEClient->setClientCallbacks(new VoltGuardClientCallback());
  }

  if (pBLEClient->isConnected()) {
    pBLEClient->disconnect();
    delay(100);
  }

  if (pBLEClient->connect(pAddress)) {
    Serial.println("[BLE] Connected to BMS device!");

    BLERemoteService* pRemoteService = pBLEClient->getService(serviceUUID);
    if (pRemoteService != nullptr) {

      // Get RX characteristic for receiving notifications
      pRxCharacteristic = pRemoteService->getCharacteristic(rxCharUUID);

      // Get TX characteristic for sending query commands
      pTxCharacteristic = pRemoteService->getCharacteristic(txCharUUID);

      if (pRxCharacteristic != nullptr) {
        if (pRxCharacteristic->canNotify() || pRxCharacteristic->canIndicate()) {
          pRxCharacteristic->registerForNotify(bmsNotifyCallback);
          Serial.println("[BLE] Subscribed to RX notifications!");
          return true;
        }
      } else {
        Serial.println("[BLE] Error: RX Characteristic not found.");
      }
    } else {
      Serial.println("[BLE] Error: BMS Service UUID not found.");
    }
  }

  Serial.println("[BLE] Connection attempt failed.");
  return false;
}

// ===============================================================
// SETUP & MAIN LOOP
// ===============================================================
void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("\n=== VoltGuard ESP32 Gateway v" VG_FW_VERSION " ===");
  topicTelemetry = String(VG_TOPIC_PREFIX) + "/" + VG_DEVICE_ID + "/telemetry";
  topicStatus    = String(VG_TOPIC_PREFIX) + "/" + VG_DEVICE_ID + "/status";

  setupWiFi();
  configTime(0, 0, "pool.ntp.org", "time.google.com");     // UTC timestamps for telemetry
#if VG_USE_TLS
  espClient.setCACert(VG_ROOT_CA);                          // verifies the broker certificate
#endif
  mqttClient.setServer(mqtt_server, mqtt_port);
  mqttClient.setKeepAlive(20);

  Wire.begin();
  oledReady = oledDisplay.begin(SSD1306_SWITCHCAPVCC, OLED_I2C_ADDR);
  if (oledReady) {
    oledDisplay.clearDisplay(); oledDisplay.setTextColor(SSD1306_WHITE); oledDisplay.setTextSize(1);
    oledDisplay.setCursor(0, 0); oledDisplay.println("VoltGuard Gateway"); oledDisplay.println("Waiting for BMS...");
    oledDisplay.display();
  } else {
    Serial.println("[OLED] Warning: display not found at I2C address 0x3C.");
  }

  BLEDevice::init("VoltGuard-ESP32-Bridge");
  BLEDevice::getScan()->setActiveScan(true);
}

void loop() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!mqttClient.connected()) { static unsigned long lastTry = 0; if (millis() - lastTry > 3000) { lastTry = millis(); reconnectMQTT(); } }
    mqttClient.loop();
  } else if (millis() - lastWiFiReconnect > 10000) {
    lastWiFiReconnect = millis();
    Serial.println("[Wi-Fi] Reconnecting...");
    WiFi.disconnect(true); delay(100); WiFi.begin(ssid, password);
  }

  if (!bleConnected) {
    if (millis() - lastBLEReconnect > 5000) { lastBLEReconnect = millis(); bleConnected = connectToBMS(); }
  } else if (millis() - lastBMSPoll > 2000) {
    lastBMSPoll = millis();
    BLERemoteCharacteristic* t = pTxCharacteristic ? pTxCharacteristic : pRxCharacteristic;
    if (t) t->writeValue(readStatusCmd, sizeof(readStatusCmd), false);
  }
  delay(50);
}
