// 살핌봇: USB 시리얼 + BLE 주행 시험 (MDD10A, 엔코더)
// BLE 이름 SALPIM, Nordic UART 서비스
// 명령: f 전진, b 후진, l 좌회전, r 우회전, s 정지, z 엔코더 0, 1~9 속도
// 주행 중 CMD_TIMEOUT_MS 동안 새 명령이 없거나 BLE가 끊기면 정지

#include <Arduino.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>

#define SVC_UUID "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
#define RX_UUID  "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  // 폰 -> 로봇
#define TX_UUID  "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  // 로봇 -> 폰

// ---- 배선 ----
const int PWM_L = 4, DIR_L = 5;
const int PWM_R = 6, DIR_R = 7;
const int ENC_LA = 15, ENC_LB = 16;
const int ENC_RA = 17, ENC_RB = 18;

// ---- 안전 센서 (3.3V 신호) ----
const int OBSTACLE = 9;   // 앞 장애물: LOW = 있음
const int CLIFF = 8;      // 바닥: HIGH = 바닥 없음
const bool USE_SENSORS = false;  // 바퀴 띄운 시험만 false, 바닥에 내리기 전 true

// ---- 방향 보정 (1단계 시험에서 맞춘 값을 그대로 옮기기) ----
const bool INVERT_L = false;
const bool INVERT_R = true;
const int ENC_SIGN_L = 1;
const int ENC_SIGN_R = -1;

const unsigned long CMD_TIMEOUT_MS = 500;
const int RAMP_STEP = 4;

// ---- 좌우 맞춤 (엔코더 방향 시험을 마친 뒤 true) ----
const bool USE_SYNC = false;
const float SYNC_KP = 0.5;   // 펄스 차이 1당 PWM 보정량
const int SYNC_MAX = 40;     // 보정 한도

volatile long countL = 0, countR = 0;
long baseL = 0, baseR = 0;
int dirNowL = 0, dirNowR = 0;
int speedPwm = 80;
int targetL = 0, targetR = 0, nowL = 0, nowR = 0;
unsigned long lastCmd = 0, lastRamp = 0, lastPrint = 0;

QueueHandle_t cmdQueue;
BLECharacteristic *txChar;
volatile bool bleConnected = false;
volatile bool bleLost = false;

class ServerCB : public BLEServerCallbacks {
  void onConnect(BLEServer *) override { bleConnected = true; }
  void onDisconnect(BLEServer *) override {
    bleConnected = false;
    bleLost = true;
    BLEDevice::startAdvertising();
  }
};

class RxCB : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic *c) override {
    uint8_t *d = c->getData();
    size_t n = c->getLength();
    for (size_t i = 0; i < n; i++) {
      char ch = d[i];
      xQueueSend(cmdQueue, &ch, 0);
    }
  }
};

void IRAM_ATTR isrL() {
  countL += (digitalRead(ENC_LA) == digitalRead(ENC_LB)) ? -ENC_SIGN_L : ENC_SIGN_L;
}
void IRAM_ATTR isrR() {
  countR += (digitalRead(ENC_RA) == digitalRead(ENC_RB)) ? -ENC_SIGN_R : ENC_SIGN_R;
}

void pwmSetup(int pin, int ch) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, 20000, 8);
#else
  ledcSetup(ch, 20000, 8);
  ledcAttachPin(pin, ch);
#endif
}

void pwmOut(int pin, int ch, int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(pin, duty);
#else
  ledcWrite(ch, duty);
#endif
}

void drive(int pwmPin, int dirPin, int ch, int value, bool invert) {
  bool forward = (value >= 0) != invert;
  digitalWrite(dirPin, forward ? HIGH : LOW);
  pwmOut(pwmPin, ch, abs(value));
}

void stopNow() {
  targetL = targetR = nowL = nowR = 0;
  pwmOut(PWM_L, 0, 0);
  pwmOut(PWM_R, 1, 0);
}

int ramp(int now, int target) {
  if (now < target) return min(now + RAMP_STEP, target);
  if (now > target) return max(now - RAMP_STEP, target);
  return now;
}

void handle(char c) {
  bool move = true;
  if (c == 'f')      { targetL = speedPwm;  targetR = speedPwm; }
  else if (c == 'b') { targetL = -speedPwm; targetR = -speedPwm; }
  else if (c == 'l') { targetL = -speedPwm; targetR = speedPwm; }
  else if (c == 'r') { targetL = speedPwm;  targetR = -speedPwm; }
  else {
    move = false;
    if (c == 's') stopNow();
    else if (c == 'z') { countL = 0; countR = 0; baseL = 0; baseR = 0; }
    else if (c >= '1' && c <= '9') speedPwm = (c - '0') * 28;
  }
  if (move) lastCmd = millis();
}

void bleSetup() {
  BLEDevice::init("SALPIM");
  BLEServer *server = BLEDevice::createServer();
  server->setCallbacks(new ServerCB());
  BLEService *svc = server->createService(SVC_UUID);

  txChar = svc->createCharacteristic(TX_UUID, BLECharacteristic::PROPERTY_NOTIFY);
  txChar->addDescriptor(new BLE2902());
  BLECharacteristic *rx = svc->createCharacteristic(
      RX_UUID, BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  rx->setCallbacks(new RxCB());

  svc->start();
  BLEAdvertising *adv = BLEDevice::getAdvertising();
  adv->addServiceUUID(SVC_UUID);
  adv->setScanResponse(true);
  BLEDevice::startAdvertising();
}

void setup() {
  Serial.begin(115200);
  pinMode(DIR_L, OUTPUT);
  pinMode(DIR_R, OUTPUT);
  pwmSetup(PWM_L, 0);
  pwmSetup(PWM_R, 1);
  stopNow();

  pinMode(ENC_LA, INPUT_PULLUP);
  pinMode(ENC_LB, INPUT_PULLUP);
  pinMode(ENC_RA, INPUT_PULLUP);
  pinMode(ENC_RB, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(ENC_LA), isrL, CHANGE);
  attachInterrupt(digitalPinToInterrupt(ENC_RA), isrR, CHANGE);

  pinMode(OBSTACLE, INPUT_PULLUP);
  pinMode(CLIFF, INPUT_PULLUP);

  cmdQueue = xQueueCreate(32, sizeof(char));
  bleSetup();
}

void loop() {
  char c;
  while (Serial.available()) handle(Serial.read());
  while (xQueueReceive(cmdQueue, &c, 0) == pdTRUE) handle(c);

  if (bleLost) {
    bleLost = false;
    stopNow();
  }

  unsigned long t = millis();
  if ((targetL || targetR) && t - lastCmd > CMD_TIMEOUT_MS) stopNow();

  if (USE_SENSORS) {
    bool backing = targetL < 0 && targetR < 0;
    bool forward = targetL > 0 && targetR > 0;
    if (digitalRead(CLIFF) == HIGH && !backing && (targetL || targetR)) stopNow();  // 낭떠러지: 후진만
    if (digitalRead(OBSTACLE) == LOW && forward) stopNow();                         // 장애물: 전진 금지
  }

  if (t - lastRamp >= 10) {
    lastRamp = t;
    nowL = ramp(nowL, targetL);
    nowR = ramp(nowR, targetR);
    // 움직임이 바뀌면 그 시점부터 새로 비교
    int dL = (nowL > 0) - (nowL < 0), dR = (nowR > 0) - (nowR < 0);
    if (dL != dirNowL || dR != dirNowR) {
      baseL = countL; baseR = countR;
      dirNowL = dL; dirNowR = dR;
    }
    int corr = 0;
    if (USE_SYNC && dL && dR) {
      long a = labs(countL - baseL), b = labs(countR - baseR);
      bool dead = (a + b > 100) && (a == 0 || b == 0);  // 한쪽 엔코더 신호 없음: 보정 끔
      if (!dead) corr = constrain((int)(SYNC_KP * (a - b)), -SYNC_MAX, SYNC_MAX);
    }
    drive(PWM_L, DIR_L, 0, dL * constrain(abs(nowL) - corr, 0, 255), INVERT_L);
    drive(PWM_R, DIR_R, 1, dR * constrain(abs(nowR) + corr, 0, 255), INVERT_R);
  }

  if (t - lastPrint >= 500) {
    lastPrint = t;
    char msg[20];  // BLE 기본 전송 크기(20바이트) 이내
    snprintf(msg, sizeof(msg), "%ld,%ld", countL, countR);
    Serial.println(msg);
    if (bleConnected) {
      txChar->setValue(msg);
      txChar->notify();
    }
  }
}
