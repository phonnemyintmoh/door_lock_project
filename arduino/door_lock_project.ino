#include <Servo.h>
#include <Adafruit_Fingerprint.h>

// UNO R4 WiFi: USB Serial talks to the Python website backend.
// Serial1 uses D0/RX and D1/TX for the fingerprint sensor at 57600 baud.
const uint8_t GREEN_LED = 7;
const uint8_t RED_LED = 8;
const uint8_t SERVO_PIN = 9;
const char SENSOR_ID[] = "front-door";
const uint8_t CLOSED_ANGLE = 0;
const uint8_t OPEN_ANGLE = 80;
const unsigned long OPEN_TIME_MS = 3000;
const unsigned long DENY_TIME_MS = 2000;
const uint32_t FP_PASSWORD = 0;
const uint16_t FP_UART_BAUD = 57600;

Servo doorServo;
Adafruit_Fingerprint finger(&Serial1, FP_PASSWORD);
String inputLine;
bool isOpen = false;
unsigned long openedAt = 0;
unsigned long deniedAt = 0;
uint16_t sensorCapacity = 0;

String jsonString(const String &json, const char *key) {
  String marker = String("\"") + key + "\"";
  int p = json.indexOf(marker);
  if (p < 0) return "";
  p = json.indexOf(':', p + marker.length());
  if (p < 0) return "";
  p = json.indexOf('"', p + 1);
  if (p < 0) return "";
  int end = json.indexOf('"', p + 1);
  if (end < 0) return "";
  return json.substring(p + 1, end);
}

bool jsonInteger(const String &json, const char *key, long &value) {
  String marker = String("\"") + key + "\"";
  int p = json.indexOf(marker);
  if (p < 0) return false;
  p = json.indexOf(':', p + marker.length());
  if (p < 0) return false;
  p++;
  while (p < (int)json.length() && isSpace(json[p])) p++;
  int end = p;
  if (end < (int)json.length() && json[end] == '-') end++;
  while (end < (int)json.length() && isDigit(json[end])) end++;
  if (end == p) return false;
  value = json.substring(p, end).toInt();
  return true;
}

String escaped(const String &s) {
  String out;
  for (unsigned int i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"' || c == '\\') { out += '\\'; out += c; }
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else if ((uint8_t)c >= 32) out += c;
  }
  return out;
}

void sendResult(const String &id, bool ok, const String &fields = "", const String &error = "") {
  Serial.print("{\"v\":1,\"id\":\""); Serial.print(escaped(id));
  Serial.print("\",\"sensor_id\":\""); Serial.print(SENSOR_ID);
  Serial.print("\",\"type\":\"result\",\"ok\":"); Serial.print(ok ? "true" : "false");
  if (ok) { if (fields.length()) { Serial.print(','); Serial.print(fields); } }
  else { Serial.print(",\"error\":\""); Serial.print(escaped(error)); Serial.print('"'); }
  Serial.println('}');
}

void sendProgress(const String &id, const String &message) {
  Serial.print("{\"v\":1,\"id\":\""); Serial.print(escaped(id));
  Serial.print("\",\"sensor_id\":\""); Serial.print(SENSOR_ID);
  Serial.print("\",\"type\":\"progress\",\"message\":\"");
  Serial.print(escaped(message)); Serial.println("\"}");
}

void lockDoor() {
  doorServo.write(CLOSED_ANGLE);
  digitalWrite(GREEN_LED, LOW);
  digitalWrite(RED_LED, LOW);
  isOpen = false;
  deniedAt = 0;
}

void openDoor() {
  doorServo.write(OPEN_ANGLE);
  digitalWrite(GREEN_LED, HIGH);
  digitalWrite(RED_LED, LOW);
  isOpen = true;
  openedAt = millis();
  deniedAt = 0;
}

void denyDoor() {
  lockDoor();
  digitalWrite(RED_LED, HIGH);
  deniedAt = millis();
}

void tickDoor() {
  unsigned long now = millis();
  if (isOpen && now - openedAt >= OPEN_TIME_MS) lockDoor();
  if (deniedAt && now - deniedAt >= DENY_TIME_MS) {
    digitalWrite(RED_LED, LOW);
    deniedAt = 0;
  }
}

bool probeSensor(String &error) {
  if (!finger.verifyPassword()) {
    error = "Fingerprint sensor did not answer. Check sensor power, TX/RX, 57600 baud, and password.";
    return false;
  }
  uint8_t status = finger.getParameters();
  if (status != FINGERPRINT_OK || finger.capacity == 0) {
    error = "Fingerprint sensor replied, but its parameters could not be read.";
    return false;
  }
  sensorCapacity = finger.capacity;
  return true;
}

bool validSlot(long slot, String &error) {
  if (slot < 0 || slot >= sensorCapacity) {
    error = "Fingerprint slot is outside the sensor capacity.";
    return false;
  }
  return true;
}

// The Adafruit library does not expose the sensor's occupied-slot bitmap.
// Use its public packet transport for the standard EF01 index-table command.
bool slotOccupied(long slot, bool &occupied, String &error) {
  uint8_t command[] = {0x1F, (uint8_t)(slot / 256)}; // ReadIndexTable, page 0 or 1
  Adafruit_Fingerprint_Packet packet(FINGERPRINT_COMMANDPACKET, sizeof(command), command);
  finger.writeStructuredPacket(packet);
  uint8_t emptyPayload = 0;
  Adafruit_Fingerprint_Packet reply(FINGERPRINT_ACKPACKET, 0, &emptyPayload);
  uint8_t result = finger.getStructuredPacket(&reply, 1800);
  if (result != FINGERPRINT_OK || reply.type != FINGERPRINT_ACKPACKET ||
      reply.length < 33 || reply.data[0] != FINGERPRINT_OK) {
    error = "Could not read the fingerprint sensor's slot table.";
    return false;
  }
  uint16_t pageSlot = slot % 256;
  occupied = (reply.data[1 + pageSlot / 8] & (1U << (pageSlot % 8))) != 0;
  return true;
}

bool waitForFinger(unsigned long deadline, String &error) {
  while ((long)(deadline - millis()) > 0) {
    tickDoor();
    uint8_t status = finger.getImage();
    if (status == FINGERPRINT_OK) return true;
    if (status != FINGERPRINT_NOFINGER) {
      error = "Fingerprint image capture failed (sensor status " + String(status, HEX) + ").";
      return false;
    }
    delay(40);
  }
  error = "Timed out waiting for a finger.";
  return false;
}

bool waitForLift(unsigned long deadline, String &error) {
  while ((long)(deadline - millis()) > 0) {
    tickDoor();
    uint8_t status = finger.getImage();
    if (status == FINGERPRINT_NOFINGER) return true;
    if (status != FINGERPRINT_OK) {
      error = "Could not check that the finger was lifted (sensor status " + String(status, HEX) + ").";
      return false;
    }
    delay(40);
  }
  error = "Please lift your finger and try again.";
  return false;
}

bool doSearch(const String &id, String &fields, String &error) {
  unsigned long deadline = millis() + 25000;
  if (!probeSensor(error)) return false;
  sendProgress(id, "Lift your finger before starting the scan.");
  if (!waitForLift(millis() + 5000, error)) return false;
  sendProgress(id, "Place your finger on the reader.");
  if (!waitForFinger(deadline - 1000, error)) {
    if (error == "Timed out waiting for a finger.") { fields = "\"result\":\"no_finger\""; return true; }
    return false;
  }
  uint8_t status = finger.image2Tz(1);
  if (status != FINGERPRINT_OK) { error = "Could not convert fingerprint image (sensor status " + String(status, HEX) + ")."; return false; }
  status = finger.fingerFastSearch();
  if (status == FINGERPRINT_NOTFOUND) fields = "\"result\":\"unknown\"";
  else if (status != FINGERPRINT_OK) { error = "Fingerprint search failed (sensor status " + String(status, HEX) + ")."; return false; }
  else if (finger.fingerID >= sensorCapacity) { error = "Sensor returned an invalid fingerprint slot."; return false; }
  else fields = String("\"result\":\"matched\",\"slot\":") + finger.fingerID;
  return true;
}

bool doEnroll(const String &id, long slot, String &fields, String &error) {
  unsigned long deadline = millis() + 45000;
  if (!probeSensor(error) || !validSlot(slot, error)) return false;
  bool occupied;
  if (!slotOccupied(slot, occupied, error)) return false;
  if (occupied) { error = "Slot already contains a template; refusing to overwrite it."; return false; }

  sendProgress(id, "Lift your finger, then place the finger to enroll.");
  if (!waitForLift(deadline, error)) return false;
  sendProgress(id, "Place your finger: first capture.");
  if (!waitForFinger(deadline, error)) return false;
  uint8_t status = finger.image2Tz(1);
  if (status != FINGERPRINT_OK) { error = "First fingerprint image could not be processed (sensor status " + String(status, HEX) + ")."; return false; }

  // Refuse a duplicate rather than overwriting or silently creating a second identity.
  status = finger.fingerFastSearch();
  if (status == FINGERPRINT_OK) { error = "This fingerprint is already stored in sensor slot " + String(finger.fingerID) + "; no template was written."; return false; }
  if (status != FINGERPRINT_NOTFOUND) { error = "Could not check for a duplicate fingerprint (sensor status " + String(status, HEX) + ")."; return false; }

  sendProgress(id, "Lift your finger completely.");
  if (!waitForLift(deadline, error)) return false;
  sendProgress(id, "Place the SAME finger again: second capture.");
  if (!waitForFinger(deadline, error)) return false;
  status = finger.image2Tz(2);
  if (status != FINGERPRINT_OK) { error = "Second fingerprint image could not be processed (sensor status " + String(status, HEX) + ")."; return false; }
  status = finger.createModel();
  if (status != FINGERPRINT_OK) { error = "The two scans did not match well enough (sensor status " + String(status, HEX) + ")."; return false; }

  if (!slotOccupied(slot, occupied, error)) return false;
  if (occupied) { error = "Slot became occupied; refusing to overwrite it."; return false; }
  if ((long)(deadline - millis()) < 3000) { error = "Enrollment timed out before the template could be saved."; return false; }
  status = finger.storeModel((uint16_t)slot);
  if (status != FINGERPRINT_OK) { error = "Sensor could not save the fingerprint (sensor status " + String(status, HEX) + ")."; return false; }
  if (!slotOccupied(slot, occupied, error)) return false;
  if (!occupied) { error = "Sensor did not confirm the saved template."; return false; }
  fields = String("\"slot\":") + slot;
  return true;
}

bool doDelete(long slot, String &fields, String &error) {
  if (!probeSensor(error) || !validSlot(slot, error)) return false;
  bool occupied;
  if (!slotOccupied(slot, occupied, error)) return false;
  if (occupied) {
    uint8_t status = finger.deleteModel((uint16_t)slot);
    if (status != FINGERPRINT_OK) { error = "Sensor could not delete the fingerprint (sensor status " + String(status, HEX) + ")."; return false; }
  }
  if (!slotOccupied(slot, occupied, error)) return false;
  if (occupied) { error = "Sensor still reports this slot occupied."; return false; }
  fields = String("\"slot\":") + slot;
  return true;
}

void handleRequest(const String &request) {
  String id = jsonString(request, "id");
  String sensorId = jsonString(request, "sensor_id");
  String operation = jsonString(request, "op");
  long version, slot;
  if (id.length() == 0 || sensorId != SENSOR_ID || !jsonInteger(request, "v", version) || version != 1) {
    sendResult(id, false, "", "Invalid request or sensor identity."); return;
  }
  String fields, error;
  if (operation == "door.open") {
    openDoor(); fields = "\"commanded_state\":\"open\"";
  } else if (operation == "door.deny") {
    denyDoor(); fields = "\"commanded_state\":\"locked\"";
  } else if (operation == "door.lock") {
    lockDoor(); fields = "\"commanded_state\":\"locked\"";
  } else if (operation == "door.status") {
    fields = String("\"commanded_state\":\"") + (isOpen ? "open" : "locked") + "\"";
  } else if (operation == "fingerprint.status") {
    if (!probeSensor(error)) { sendResult(id, false, "", error); return; }
    fields = String("\"ready\":true,\"capacity\":") + sensorCapacity + ",\"first_slot\":0";
  } else if (operation == "fingerprint.search") {
    if (!doSearch(id, fields, error)) { sendResult(id, false, "", error); return; }
  } else if (operation == "fingerprint.enroll") {
    if (!jsonInteger(request, "slot", slot)) { sendResult(id, false, "", "Enrollment request needs a numeric slot."); return; }
    if (!doEnroll(id, slot, fields, error)) { sendResult(id, false, "", error); return; }
  } else if (operation == "fingerprint.delete") {
    if (!jsonInteger(request, "slot", slot)) { sendResult(id, false, "", "Delete request needs a numeric slot."); return; }
    if (!doDelete(slot, fields, error)) { sendResult(id, false, "", error); return; }
  } else {
    sendResult(id, false, "", "Unsupported bridge operation."); return;
  }
  sendResult(id, true, fields);
}

void setup() {
  pinMode(GREEN_LED, OUTPUT);
  pinMode(RED_LED, OUTPUT);
  digitalWrite(GREEN_LED, LOW);
  digitalWrite(RED_LED, LOW);
  doorServo.attach(SERVO_PIN, 600, 2400);
  doorServo.write(CLOSED_ANGLE);
  Serial.begin(115200);  // USB serial bridge to the website backend
  Serial1.begin(FP_UART_BAUD);
  finger.begin(FP_UART_BAUD);
  // Deliberately do not enroll, delete, or otherwise change stored templates here.
}

void loop() {
  tickDoor();
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (inputLine.length()) handleRequest(inputLine);
      inputLine = "";
    } else if (c != '\r') {
      if (inputLine.length() < 1024) inputLine += c;
      else inputLine = "";
    }
    tickDoor();
  }
}
