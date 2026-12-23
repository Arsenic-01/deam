/*
 * PowerGrid — ESP32 / Wokwi Automatic Load-Shedding Controller
 * Fully aligned with the PowerGrid Flask + MQTT Dashboard:
 *   - Unified P1 -> P5 priority table (matches config.py)
 *   - Full remote command support: <CMD>:ON, <CMD>:OFF, ALL_OFF, RESET
 *   - Accurate telemetry: {key}, {key}Requested, {key}Condition
 *   - Potentiometer smoothing + hysteresis to prevent relay chatter
 *   - Non-blocking WiFi/MQTT reconnect, debounce, buzzer patterns & diff LCD
 *   - ArduinoJson v7 API (no deprecated StaticJsonDocument)
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>

// ==========================================
// WIFI & MQTT CONFIGURATION
// ==========================================

const char* WIFI_SSID     = "Wokwi-GUEST";
const char* WIFI_PASSWORD = "";

const char* MQTT_BROKER   = "broker.hivemq.com";
const int   MQTT_PORT     = 1883;

const char* TELEMETRY_TOPIC = "power_management/goutami/telemetry";
const char* COMMAND_TOPIC   = "power_management/goutami/command";

WiFiClient espClient;
PubSubClient mqttClient(espClient);

// ==========================================
// HARDWARE PINS
// ==========================================

const int POT_PIN        = 34;  // Analog input (supply simulator: 500-3000 W)
const int RESET_BTN_PIN  = 4;   // Active-LOW pushbutton (INPUT_PULLUP)
const int BUZZER_PIN     = 33;  // Piezo buzzer (pin 2 = signal, pin 1 = GND)
const int STATUS_LED_PIN = 2;   // Optional onboard LED: MQTT connection status

// ==========================================
// LCD (I2C 0x27, 16x2)
// ==========================================

LiquidCrystal_I2C lcd(0x27, 16, 2);
String lastLcdRow0 = "";
String lastLcdRow1 = "";

// ==========================================
// APPLIANCE PRIORITY TABLE (P1 = HIGHEST -> P5 = LOWEST)
// Matches dashboard config.py 1:1
// ==========================================

enum LoadCondition {
  COND_OFF = 0,
  COND_RUNNING = 1,
  COND_SHED = 2,
  COND_WAITING = 3
};

struct Appliance {
  const char* key;           // JSON key (actual ON/OFF)
  const char* reqKey;        // JSON key (requested ON/OFF)
  const char* condKey;       // JSON key (running/shed/waiting/off)
  const char* command;       // MQTT command prefix
  const char* shortName;     // Compact label for 16x2 LCD
  const char* label;         // Serial log label
  int pin;                   // ESP32 GPIO controlling relay module IN (active-HIGH NPN)
  int power;                 // Rated load in Watts
  bool defaultRequested;     // Boot / RESET desired state
  bool requested;            // Current desired state
  bool active;               // Current physical relay state
  LoadCondition condition;   // Detailed state for dashboard
};

Appliance appliances[] = {
  { "emergency", "emergencyRequested", "emergencyCondition", "EMERGENCY", "EMG", "Emergency Light", 13, 100, true,  true,  false, COND_OFF },
  { "computer",  "computerRequested",  "computerCondition",  "COMPUTER",  "CMP", "Computer",        27, 300, true,  true,  false, COND_OFF },
  { "fan",       "fanRequested",       "fanCondition",       "FAN",       "FAN", "Fan",             25, 200, true,  true,  false, COND_OFF },
  { "pump",      "pumpRequested",      "pumpCondition",      "PUMP",      "PMP", "Water Pump",      26, 500, false, false, false, COND_OFF },
  { "ac",        "acRequested",        "acCondition",        "AC",        "AC",  "AC",              14, 800, true,  true,  false, COND_OFF },
};

const size_t APPLIANCE_COUNT = sizeof(appliances) / sizeof(appliances[0]);

// ==========================================
// TIMING, HYSTERESIS & STATE
// ==========================================

const unsigned long TELEMETRY_INTERVAL_MS = 2000;
const unsigned long CONTROL_INTERVAL_MS   = 100;
const unsigned long LCD_INTERVAL_MS       = 250;
const unsigned long MQTT_RETRY_MS         = 3000;
const unsigned long WIFI_RETRY_MS         = 5000;
const unsigned long RESTORE_COOLDOWN_MS   = 600;
const unsigned long DEBOUNCE_MS           = 50;

const int SUPPLY_MIN_W = 500;
const int SUPPLY_MAX_W = 3000;
const int ADC_SAMPLES  = 4;
const int RESTORE_HYSTERESIS_W = 20;  // Extra margin before restoring a shed load

unsigned long lastTelemetryMs   = 0;
unsigned long lastControlMs     = 0;
unsigned long lastLcdMs         = 0;
unsigned long lastMqttAttemptMs = 0;
unsigned long lastWifiAttemptMs = 0;
unsigned long lastShedMs        = 0;
unsigned long lastBlinkMs       = 0;

int availablePower = 1800;
int currentLoad    = 0;
int adcBuffer[ADC_SAMPLES] = { 0 };
int adcIndex = 0;
bool adcPrimed = false;

bool statusBlinkState = false;
bool forceTelemetryNow = false;
bool autoDriftEnabled = false;
unsigned long lastAutoDriftMs = 0;
const unsigned long AUTO_DRIFT_INTERVAL_MS = 2000;
int autoDriftSupply = 1800;

// Button debounce state
int btnState       = HIGH;
int lastBtnReading = HIGH;
unsigned long lastDebounceMs = 0;

// ==========================================
// HELPERS
// ==========================================

const char* conditionToString(LoadCondition c) {
  switch (c) {
    case COND_RUNNING: return "running";
    case COND_SHED:    return "shed";
    case COND_WAITING: return "waiting";
    default:           return "off";
  }
}

void beepAlert(int freqHz, int durationMs) {
  tone(BUZZER_PIN, freqHz, durationMs);
}

int readSmoothedSupply() {
  int raw = analogRead(POT_PIN);
  if (!adcPrimed) {
    for (int i = 0; i < ADC_SAMPLES; i++) adcBuffer[i] = raw;
    adcPrimed = true;
  } else {
    adcBuffer[adcIndex] = raw;
    adcIndex = (adcIndex + 1) % ADC_SAMPLES;
  }

  long sum = 0;
  for (int i = 0; i < ADC_SAMPLES; i++) sum += adcBuffer[i];
  int avgAdc = (int)(sum / ADC_SAMPLES);

  int watts = map(avgAdc, 0, 4095, SUPPLY_MIN_W, SUPPLY_MAX_W);
  // Quantize to 10 W steps to eliminate ADC flicker
  watts = ((watts + 5) / 10) * 10;
  return constrain(watts, SUPPLY_MIN_W, SUPPLY_MAX_W);
}

int readSupplyWatts() {
  if (autoDriftEnabled) {
    unsigned long now = millis();
    if (now - lastAutoDriftMs >= AUTO_DRIFT_INTERVAL_MS) {
      lastAutoDriftMs = now;
      int step = (random(100) < 25)
        ? random(-550, 551)
        : random(-180, 181);
      autoDriftSupply = constrain(autoDriftSupply + step, SUPPLY_MIN_W, SUPPLY_MAX_W);
      autoDriftSupply = ((autoDriftSupply + 5) / 10) * 10;
      Serial.printf("[AUTO-DRIFT] Supply -> %d W\n", autoDriftSupply);
    }
    return autoDriftSupply;
  }
  return readSmoothedSupply();
}

void applyPin(Appliance& app) {
  digitalWrite(app.pin, app.active ? HIGH : LOW);
}

int computeActiveLoad() {
  int total = 0;
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    if (appliances[i].active) total += appliances[i].power;
  }
  return total;
}

int countShedOrWaiting() {
  int n = 0;
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    if (appliances[i].condition == COND_SHED || appliances[i].condition == COND_WAITING) {
      n++;
    }
  }
  return n;
}

const char* systemStatusText() {
  if (currentLoad > availablePower) return "POWER SHORTAGE";
  return "POWER BALANCED";
}

// ==========================================
// LOAD BALANCING ENGINE (PRIORITY P1 -> P5)
// ==========================================

void balanceLoads() {
  unsigned long now = millis();
  bool anyShed = false;
  bool anyRestored = false;
  bool anyStateChanged = false;

  // Step 1: Switch off any appliance that is no longer requested
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    Appliance& app = appliances[i];
    if (!app.requested && (app.active || app.condition != COND_OFF)) {
      app.active = false;
      app.condition = COND_OFF;
      applyPin(app);
      anyStateChanged = true;
      Serial.printf("[OFF]      %s (%d W)\n", app.label, app.power);
    }
  }

  currentLoad = computeActiveLoad();

  // Step 2: Shed lowest priority active loads first (P5 -> P1) if overloaded
  for (int i = (int)APPLIANCE_COUNT - 1; i >= 0; i--) {
    if (currentLoad <= availablePower) break;
    Appliance& app = appliances[i];
    if (app.active) {
      app.active = false;
      app.condition = app.requested ? COND_SHED : COND_OFF;
      applyPin(app);
      currentLoad -= app.power;
      lastShedMs = now;
      anyShed = true;
      anyStateChanged = true;
      Serial.printf("[SHED]     %s (%d W) -> Load now %d W / %d W\n",
                    app.label, app.power, currentLoad, availablePower);
    }
  }

  // Step 3: Restore / start requested loads in priority order (P1 -> P5)
  // Apply short cooldown & hysteresis after a shed event to stop relay chatter
  bool allowRestore = (now - lastShedMs >= RESTORE_COOLDOWN_MS);
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    Appliance& app = appliances[i];
    if (!app.requested || app.active) continue;

    int required = availablePower - (app.condition == COND_SHED ? RESTORE_HYSTERESIS_W : 0);
    if (allowRestore && (currentLoad + app.power <= required)) {
      app.active = true;
      app.condition = COND_RUNNING;
      applyPin(app);
      currentLoad += app.power;
      anyRestored = true;
      anyStateChanged = true;
      Serial.printf("[RESTORED] %s (%d W) -> Load now %d W / %d W\n",
                    app.label, app.power, currentLoad, availablePower);
    } else if (app.condition != COND_SHED) {
      if (app.condition != COND_WAITING) {
        app.condition = COND_WAITING;
        anyStateChanged = true;
        Serial.printf("[WAITING]  %s (%d W) - insufficient headroom\n",
                      app.label, app.power);
      }
    }
  }

  currentLoad = computeActiveLoad();

  if (anyShed) {
    beepAlert(1800, 140);
  } else if (anyRestored) {
    beepAlert(2400, 60);
  }

  if (anyStateChanged) {
    forceTelemetryNow = true;
  }
}

// ==========================================
// SYSTEM COMMAND ACTIONS
// ==========================================

void resetLoads() {
  Serial.println("[CMD] RESET -> Restoring default circuit requests");
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    appliances[i].requested = appliances[i].defaultRequested;
    appliances[i].condition = appliances[i].active ? COND_RUNNING : COND_OFF;
  }
  lastShedMs = 0;  // Allow immediate re-evaluation
  beepAlert(1500, 100);
  balanceLoads();
  forceTelemetryNow = true;
}

void turnAllOff() {
  Serial.println("[CMD] ALL_OFF -> Switching off all circuits");
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    appliances[i].requested = false;
    appliances[i].active = false;
    appliances[i].condition = COND_OFF;
    applyPin(appliances[i]);
  }
  currentLoad = 0;
  beepAlert(900, 160);
  forceTelemetryNow = true;
}

void setApplianceRequest(const String& cmdPrefix, bool turnOn) {
  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    Appliance& app = appliances[i];
    if (cmdPrefix.equalsIgnoreCase(app.command)) {
      app.requested = turnOn;
      if (!turnOn) {
        app.active = false;
        app.condition = COND_OFF;
        applyPin(app);
      } else if (!app.active) {
        // Explicit ON request starts in WAITING until balanceLoads() checks headroom
        app.condition = COND_WAITING;
      }
      Serial.printf("[CMD] %s:%s\n", app.command, turnOn ? "ON" : "OFF");
      lastShedMs = 0;
      balanceLoads();
      forceTelemetryNow = true;
      return;
    }
  }
  Serial.printf("[CMD] Unknown appliance command: %s\n", cmdPrefix.c_str());
}

// ==========================================
// MQTT CALLBACK & CONNECTION
// ==========================================

void mqttCallback(char* topic, byte* payload, unsigned int length) {
  String message;
  message.reserve(length);
  for (unsigned int i = 0; i < length; i++) {
    message += (char)payload[i];
  }
  message.trim();
  message.toUpperCase();

  Serial.printf("[MQTT RX] %s -> %s\n", topic, message.c_str());

  if (String(topic) != COMMAND_TOPIC) return;

  if (message == "RESET") {
    resetLoads();
  } else if (message == "ALL_OFF") {
    turnAllOff();
  } else if (message == "AUTO:ON") {
    autoDriftEnabled = true;
    autoDriftSupply = availablePower;
    lastAutoDriftMs = 0;
    Serial.println("[CMD] AUTO:ON -> Auto-drift enabled (500-3000 W)");
  } else if (message == "AUTO:OFF") {
    autoDriftEnabled = false;
    Serial.println("[CMD] AUTO:OFF -> Manual potentiometer restored");
  } else {
    int sep = message.indexOf(':');
    if (sep > 0) {
      String target = message.substring(0, sep);
      String action = message.substring(sep + 1);
      target.trim();
      action.trim();
      if (action == "ON") {
        setApplianceRequest(target, true);
      } else if (action == "OFF") {
        setApplianceRequest(target, false);
      } else {
        Serial.printf("[MQTT] Invalid action '%s'\n", action.c_str());
      }
    }
  }
}

void maintainWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;

  unsigned long now = millis();
  if (now - lastWifiAttemptMs < WIFI_RETRY_MS) return;
  lastWifiAttemptMs = now;

  Serial.println("[WiFi] Reconnecting...");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void maintainMQTT() {
  if (WiFi.status() != WL_CONNECTED) return;
  if (mqttClient.connected()) return;

  unsigned long now = millis();
  if (now - lastMqttAttemptMs < MQTT_RETRY_MS) return;
  lastMqttAttemptMs = now;

  String clientId = "PowerGrid-ESP32-" + String((uint32_t)random(0xFFFF), HEX);
  Serial.printf("[MQTT] Connecting to %s:%d as %s...\n",
                MQTT_BROKER, MQTT_PORT, clientId.c_str());

  if (mqttClient.connect(clientId.c_str())) {
    Serial.println("[MQTT] Connected!");
    if (mqttClient.subscribe(COMMAND_TOPIC, 1)) {
      Serial.printf("[MQTT] Subscribed to %s\n", COMMAND_TOPIC);
    } else {
      Serial.println("[MQTT] Subscription failed!");
    }
    forceTelemetryNow = true;
  } else {
    Serial.printf("[MQTT] Connect failed (state=%d)\n", mqttClient.state());
  }
}

void publishTelemetry() {
  if (!mqttClient.connected()) return;

  JsonDocument doc;
  doc["availablePower"] = availablePower;
  doc["currentLoad"]    = currentLoad;
  doc["remainingPower"] = availablePower - currentLoad;
  doc["status"]         = systemStatusText();
  doc["timestamp"]      = millis();

  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    const Appliance& app = appliances[i];
    doc[app.key]     = app.active;
    doc[app.reqKey]  = app.requested;
    doc[app.condKey] = conditionToString(app.condition);
  }

  char buffer[700];
  size_t len = serializeJson(doc, buffer, sizeof(buffer));

  if (mqttClient.publish(TELEMETRY_TOPIC, (const uint8_t*)buffer, (unsigned int)len, false)) {
    Serial.printf("[MQTT TX] %s\n", buffer);
  } else {
    Serial.printf("[MQTT TX FAILED] state=%d\n", mqttClient.state());
  }
}

// ==========================================
// BUTTON & STATUS LED
// ==========================================

void handleResetButton() {
  int reading = digitalRead(RESET_BTN_PIN);
  if (reading != lastBtnReading) {
    lastDebounceMs = millis();
  }
  if ((millis() - lastDebounceMs) > DEBOUNCE_MS) {
    if (reading != btnState) {
      btnState = reading;
      if (btnState == LOW) {
        resetLoads();
      }
    }
  }
  lastBtnReading = reading;
}

void updateStatusLED() {
  unsigned long now = millis();
  if (mqttClient.connected()) {
    digitalWrite(STATUS_LED_PIN, HIGH);
  } else if (WiFi.status() == WL_CONNECTED) {
    if (now - lastBlinkMs >= 500) {
      lastBlinkMs = now;
      statusBlinkState = !statusBlinkState;
      digitalWrite(STATUS_LED_PIN, statusBlinkState ? HIGH : LOW);
    }
  } else {
    if (now - lastBlinkMs >= 150) {
      lastBlinkMs = now;
      statusBlinkState = !statusBlinkState;
      digitalWrite(STATUS_LED_PIN, statusBlinkState ? HIGH : LOW);
    }
  }
}

// ==========================================
// DIFF-BASED LCD DISPLAY (NO FLICKER)
// ==========================================

void writeLcdRow(int row, const String& text, String& prev) {
  String padded = text;
  if (padded.length() > 16) padded = padded.substring(0, 16);
  while (padded.length() < 16) padded += ' ';
  if (padded != prev) {
    lcd.setCursor(0, row);
    lcd.print(padded);
    prev = padded;
  }
}

void updateLCD() {
  char row0[20];
  snprintf(row0, sizeof(row0), "S:%4dW L:%4dW%c",
           availablePower,
           currentLoad,
           mqttClient.connected() ? 'M' : '!');

  String row1;
  int shedWait = countShedOrWaiting();
  if (currentLoad == 0) {
    row1 = "ALL LOADS OFF";
  } else if (currentLoad > availablePower) {
    row1 = "OVERLOAD ALERT!";
  } else if (shedWait > 0) {
    row1 = "SHED:";
    for (int i = (int)APPLIANCE_COUNT - 1; i >= 0; i--) {
      if (appliances[i].condition == COND_SHED || appliances[i].condition == COND_WAITING) {
        if (row1.length() + 1 + strlen(appliances[i].shortName) <= 16) {
          row1 += ' ';
          row1 += appliances[i].shortName;
        }
      }
    }
  } else {
    row1 = "STATUS: BALANCED";
  }

  writeLcdRow(0, String(row0), lastLcdRow0);
  writeLcdRow(1, row1, lastLcdRow1);
}

// ==========================================
// SETUP
// ==========================================

void setup() {
  Serial.begin(115200);
  Serial.println("\n=== POWERGRID ESP32 CONTROLLER ===");

  for (size_t i = 0; i < APPLIANCE_COUNT; i++) {
    pinMode(appliances[i].pin, OUTPUT);
    digitalWrite(appliances[i].pin, LOW);
  }

  pinMode(RESET_BTN_PIN, INPUT_PULLUP);
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(STATUS_LED_PIN, OUTPUT);
  digitalWrite(STATUS_LED_PIN, LOW);

  lcd.init();
  lcd.backlight();
  writeLcdRow(0, "POWERGRID v2.0", lastLcdRow0);
  writeLcdRow(1, "Booting WiFi...", lastLcdRow1);

  // Initial WiFi connect (non-blocking timeout of 8s so local shedding still works offline)
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  unsigned long wifiStart = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - wifiStart < 8000) {
    delay(250);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("[WiFi] Connected! IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("[WiFi] Offline at boot; will retry in background");
  }

  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setKeepAlive(30);
  mqttClient.setSocketTimeout(5);
  mqttClient.setBufferSize(768);
  mqttClient.setCallback(mqttCallback);

  // Prime supply reading and perform first load balance
  availablePower = readSmoothedSupply();
  lastShedMs = 0;
  balanceLoads();
  updateLCD();
}

// ==========================================
// MAIN LOOP
// ==========================================

void loop() {
  unsigned long now = millis();

  // 1. Keep WiFi & MQTT alive
  maintainWiFi();
  maintainMQTT();
  mqttClient.loop();

  // 2. Physical reset button & status LED
  handleResetButton();
  updateStatusLED();

  // 3. Read supply & run priority load balancing
  if (now - lastControlMs >= CONTROL_INTERVAL_MS) {
    lastControlMs = now;
    availablePower = readSupplyWatts();
    balanceLoads();
  }

  // 4. Refresh LCD (diff-only, no flicker)
  if (now - lastLcdMs >= LCD_INTERVAL_MS) {
    lastLcdMs = now;
    updateLCD();
  }

  // 5. Publish telemetry on interval OR immediately on state change
  if (forceTelemetryNow || (now - lastTelemetryMs >= TELEMETRY_INTERVAL_MS)) {
    if (mqttClient.connected()) {
      forceTelemetryNow = false;
      lastTelemetryMs = now;
      publishTelemetry();
    } else if (now - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
      lastTelemetryMs = now;
    }
  }
}
