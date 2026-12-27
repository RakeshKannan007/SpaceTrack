/*
  SPACE SENTINEL BOARD  -  ESP8266 (NodeMCU or Wemos D1 mini)
  Final Hardware: 4 compass LEDs (N, E, S, W) + 2 SG90 servos
                  No motor driver, no external power supply, no 5V converter.
                  Servos powered directly from ESP8266 VU (5V USB) pin.

  Receives 10 frames per second over Wi-Fi (UDP port 4210) or USB Serial:

      F,<4 compass LEDs>,<servo1>,<servo2>\n
      e.g.  F,1000,90,90

      F        = frame header
      4 LEDs   = clockwise compass: N, E, S, W (1 = on, 0 = off)
      servo1   = SG90 Motor 1 angle (0-180, 90 = centre, pitch UP sweep)
      servo2   = SG90 Motor 2 angle (0-180, 90 = centre, pitch DOWN sweep)

  USB 5V (VU) POWER NOTES:
    - Both SG90 red (+) wires connect to the NodeMCU VU pin (5V on Wemos D1 mini).
    - NEVER connect servos to the 3V3 pin.
    - To prevent USB brownouts/reboots when both SG90s move, this sketch ramps
      each servo smoothly in small steps and alternates updates between M1 and M2
      so both motors never draw peak startup current at the exact same millisecond.
*/

#include <ESP8266WiFi.h>
#include <WiFiUdp.h>
#include <Servo.h>
#include "secrets.h"

// ================================ SETTINGS ================================

// 4 compass LED pins (each wired through a 220-330 ohm resistor to GND)
const int LED_N = D0;   // North (front)
const int LED_E = D1;   // East  (right)
const int LED_S = D2;   // South (back)
const int LED_W = D5;   // West  (left)

// 2 SG90 servo signal pins (orange/yellow wires)
const int MOTOR1_PIN = D6;   // Motor 1: Pitch UP (sweeps continuously when moving up)
const int MOTOR2_PIN = D7;   // Motor 2: Pitch DOWN (sweeps continuously when moving down)

// If a servo turns the wrong way, change false to true.
const bool MOTOR1_REVERSED = false;
const bool MOTOR2_REVERSED = false;

// Current-limiting ramp for USB VU (5V) power:
// Moves one servo at a time by at most SERVO_MAX_STEP degrees every SERVO_STEP_MS.
// Keeps USB current draw low so the ESP8266 does not brown out or reboot.
const int SERVO_MAX_STEP = 8;
const unsigned long SERVO_STEP_MS = 18;

// Wi-Fi Access Point fallback (or primary mode when ALWAYS_USE_OWN_WIFI = true)
const char* OWN_WIFI_NAME     = "SpaceSentinel";
const char* OWN_WIFI_PASSWORD = "sentinel123";
const bool  ALWAYS_USE_OWN_WIFI = true;

// ==========================================================================

const int PORT = 4210;
const unsigned long QUIET_MS = 3000;
const int LED_PINS[4] = {LED_N, LED_E, LED_S, LED_W};

WiFiUDP udp;
Servo motor1;
Servo motor2;

int motor1Current = 90;
int motor2Current = 90;
int motor1Target  = 90;
int motor2Target  = 90;
unsigned long lastServoStepAt = 0;
bool stepMotor1Next = true;

bool usingOwnWifi = false;
bool appConnected = false;
unsigned long lastMessageAt = 0;
unsigned long lastOkAt = 0;
unsigned long lastHelpAt = 0;

// ------------------------------------------------------------ LEDs & SG90 Servos

void setLed(int led, bool on) {
  if (led < 0 || led >= 4) return;
  digitalWrite(LED_PINS[led], on ? HIGH : LOW);
}

void setAllLeds(bool on) {
  for (int i = 0; i < 4; i++) setLed(i, on);
}

void setMotorTargets(int angle1, int angle2) {
  angle1 = constrain(angle1, 0, 180);
  angle2 = constrain(angle2, 0, 180);
  if (MOTOR1_REVERSED) angle1 = 180 - angle1;
  if (MOTOR2_REVERSED) angle2 = 180 - angle2;
  motor1Target = angle1;
  motor2Target = angle2;
}

int stepToward(int current, int target) {
  if (current < target) return min(current + SERVO_MAX_STEP, target);
  if (current > target) return max(current - SERVO_MAX_STEP, target);
  return current;
}

// Smoothly steps one servo per interval to avoid simultaneous USB 5V current spikes.
void updateServos() {
  unsigned long now = millis();
  if (now - lastServoStepAt < SERVO_STEP_MS) return;
  lastServoStepAt = now;

  bool m1Needs = (motor1Current != motor1Target);
  bool m2Needs = (motor2Current != motor2Target);
  if (!m1Needs && !m2Needs) return;

  if (m1Needs && (!m2Needs || stepMotor1Next)) {
    motor1Current = stepToward(motor1Current, motor1Target);
    motor1.write(motor1Current);
    stepMotor1Next = false;
  } else if (m2Needs) {
    motor2Current = stepToward(motor2Current, motor2Target);
    motor2.write(motor2Current);
    stepMotor1Next = true;
  }
}

void moveServosBlocking(int angle1, int angle2) {
  setMotorTargets(angle1, angle2);
  while (motor1Current != motor1Target || motor2Current != motor2Target) {
    updateServos();
    delay(5);
  }
}

void restPosition() {
  setAllLeds(false);
  setMotorTargets(90, 90);
}

void selfTest() {
  Serial.println("Self-test: N, E, S, W LEDs, then SG90 Motor 1 and Motor 2 (smooth VU-safe sweep).");
  for (int i = 0; i < 4; i++) {
    setAllLeds(false);
    setLed(i, true);
    delay(300);
  }
  setAllLeds(false);
  moveServosBlocking(60, 90);  delay(150);
  moveServosBlocking(120, 90); delay(150);
  moveServosBlocking(90, 90);  delay(150);
  moveServosBlocking(90, 60);  delay(150);
  moveServosBlocking(90, 120); delay(150);
  moveServosBlocking(90, 90);
}

// ------------------------------------------------------------ Wi-Fi

bool joinYourWifi() {
  Serial.print("Joining Wi-Fi \"");
  Serial.print(WIFI_SSID);
  Serial.println("\" ...");
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleepMode(WIFI_NONE_SLEEP);
  WiFi.hostname("space-sentinel");
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  unsigned long start = millis();
  int step = 0;
  while (millis() - start < 30000) {
    if (WiFi.status() == WL_CONNECTED) {
      setAllLeds(true);
      delay(800);
      setAllLeds(false);
      return true;
    }
    setAllLeds(false);
    setLed(step % 4, true);
    step++;
    delay(250);
  }
  setAllLeds(false);
  return false;
}

void startOwnWifi() {
  WiFi.disconnect();
  WiFi.mode(WIFI_AP);
  WiFi.softAP(OWN_WIFI_NAME, OWN_WIFI_PASSWORD);
  usingOwnWifi = true;
  for (int i = 0; i < 3; i++) {
    setAllLeds(true);  delay(180);
    setAllLeds(false); delay(180);
  }
}

void printAddress() {
  Serial.println();
  Serial.println("==================================================================");
  if (usingOwnWifi) {
    Serial.print("Connect laptop to Wi-Fi \"");
    Serial.print(OWN_WIFI_NAME);
    Serial.print("\" (password: ");
    Serial.print(OWN_WIFI_PASSWORD);
    Serial.println(")");
    Serial.print("App -> ESP8266 board -> Wi-Fi -> IP: ");
    Serial.println(WiFi.softAPIP());
  } else if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Joined \"");
    Serial.print(WIFI_SSID);
    Serial.print("\" -> Board IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("Wi-Fi disconnected. Reconnecting...");
  }
  Serial.println("==================================================================");
}

// ------------------------------------------------------------ Frame parser

// Parses "F,1000,90,90" (4 compass LEDs: N, E, S, W + 2 SG90 servo angles).
bool handleMessage(String message) {
  message.trim();
  if (!message.startsWith("F,")) return false;
  if (message.length() < 10) return false;       // "F," (2) + 4 bits + "," (1) + "0,0" (3)
  if (message.charAt(6) != ',') return false;

  String angles = message.substring(7);
  int comma = angles.indexOf(',');
  if (comma < 0) return false;
  int angle1 = angles.substring(0, comma).toInt();
  int angle2 = angles.substring(comma + 1).toInt();

  bool ledOn[4] = {false, false, false, false};
  for (int i = 0; i < 4; i++) {
    char c = message.charAt(2 + i);
    if (c != '0' && c != '1') return false;
    ledOn[i] = (c == '1');
  }

  for (int i = 0; i < 4; i++) setLed(i, ledOn[i]);
  setMotorTargets(angle1, angle2);
  return true;
}

void readMessages() {
  // 1. Check Wi-Fi UDP packets
  int size = udp.parsePacket();
  if (size > 0) {
    char text[64];
    int length = udp.read(text, sizeof(text) - 1);
    if (length > 0) {
      text[length] = '\0';
      if (handleMessage(String(text))) {
        lastMessageAt = millis();
        if (!appConnected) {
          appConnected = true;
          Serial.println("App connected (Wi-Fi).");
        }
        if (millis() - lastOkAt > 1000) {
          udp.beginPacket(udp.remoteIP(), udp.remotePort());
          udp.print("OK\n");
          udp.endPacket();
          lastOkAt = millis();
        }
      }
    }
  }

  // 2. Also allow USB Serial frames
  if (Serial.available()) {
    String line = Serial.readStringUntil('\n');
    if (handleMessage(line)) {
      lastMessageAt = millis();
      if (!appConnected) {
        appConnected = true;
        Serial.println("App connected (USB).");
      }
      if (millis() - lastOkAt > 1000) {
        Serial.print("OK\n");
        lastOkAt = millis();
      }
    }
  }
}

// ------------------------------------------------------------ Setup & Loop

void setup() {
  Serial.begin(115200);
  delay(250);
  Serial.println("\nSPACE SENTINEL BOARD (ESP8266 + 4 LEDs N/E/S/W + 2 SG90 Servos on VU 5V)");
  Serial.println("HELLO SPACE SENTINEL");

  for (int i = 0; i < 4; i++) pinMode(LED_PINS[i], OUTPUT);
  motor1.attach(MOTOR1_PIN, 544, 2400);
  motor2.attach(MOTOR2_PIN, 544, 2400);
  motor1.write(90);
  delay(150);
  motor2.write(90);
  delay(150);
  selfTest();

  if (ALWAYS_USE_OWN_WIFI || !joinYourWifi()) {
    startOwnWifi();
  }
  udp.begin(PORT);
  printAddress();
  lastHelpAt = millis();
}

void loop() {
  readMessages();
  updateServos();

  if (millis() - lastMessageAt > QUIET_MS) {
    if (appConnected) {
      appConnected = false;
      restPosition();
      Serial.println("No messages from app: waiting.");
    }
    setLed(0, millis() % 2000 < 100);  // N LED heartbeat blink
    if (millis() - lastHelpAt > 10000) {
      printAddress();
      lastHelpAt = millis();
    }
  }
  delay(2);
}
