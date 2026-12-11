#pragma once

#include <ArduinoJson.h>
#include <WebSocketsClient.h>
#include <bearssl/bearssl.h>
#include <sys/time.h>

// D5/D6/D7 are GPIO 14/12/13 on the existing NodeMCU and 74HC595.
namespace PhaseEOutput {
constexpr uint32_t data = 1U << 14;
constexpr uint32_t clock = 1U << 12;
constexpr uint32_t latch = 1U << 13;
volatile uint16_t remaining = 0;
volatile uint16_t lease = 0;
volatile uint8_t active = 0;
volatile bool leaseFault = false;

constexpr uint8_t demo = 64;
constexpr uint8_t horn = 128;
constexpr uint16_t pulseTicks = 30;
constexpr uint16_t guardTicks = 2000;
enum class DemoState : uint8_t { idle, running, gap, cancelling };
volatile DemoState demoState = DemoState::idle;
volatile uint16_t demoTicks = 0;

// The timer runs even while TLS, network I/O or the main loop is stalled.
inline void IRAM_ATTR write(uint8_t value) {
  GPOC = latch;
  for (uint8_t mask = 128; mask; mask >>= 1) {
    if (value & mask) GPOS = data;
    else GPOC = data;
    GPOS = clock;
    GPOC = clock;
  }
  GPOS = latch;
}

inline void IRAM_ATTR cancelDemo() {
  if (demoState != DemoState::running) return;
  write(0);
  active = 0;
  remaining = 0;
  demoState = DemoState::gap;
  demoTicks = 3;
}

void IRAM_ATTR tickDemo() {
  if (demoState == DemoState::idle) return;
  if (demoTicks) --demoTicks;
  if (demoState == DemoState::running) {
    if (!lease) leaseFault = true;
    if (!lease || !demoTicks) cancelDemo();
  } else if (!demoTicks) {
    if (demoState == DemoState::gap) {
      write(horn);
      demoState = DemoState::cancelling;
      demoTicks = pulseTicks;
    } else {
      write(0);
      demoState = DemoState::idle;
    }
  }
}

bool startOriginal() {
  if (demoState != DemoState::idle) return false;
  delay(30);
  noInterrupts();
  const bool allowed = lease && !leaseFault && demoState == DemoState::idle;
  if (allowed) {
    remaining = pulseTicks;
    active = demo;
    demoTicks = guardTicks;
    demoState = DemoState::running;
    write(demo);
  }
  interrupts();
  return allowed;
}

void IRAM_ATTR tick() {
  if (lease) --lease;
  tickDemo();
  if (remaining) --remaining;
  if (active && (!remaining || !lease)) {
    if (!lease) leaseFault = true;
    write(0);
    active = 0;
    remaining = 0;
  }
}

void stop(bool revoke = false) {
  noInterrupts();
  cancelDemo();
  if (demoState != DemoState::cancelling) write(0);
  remaining = 0;
  active = 0;
  if (revoke) lease = 0;
  interrupts();
}

void begin() {
  pinMode(14, OUTPUT);
  pinMode(12, OUTPUT);
  pinMode(13, OUTPUT);
  GPOC = data | clock | latch;
  stop(true);
  timer1_attachInterrupt(tick);
  timer1_enable(TIM_DIV16, TIM_EDGE, TIM_LOOP);
  timer1_write(50000);  // 10 ms at 80 MHz / 16
  Serial.println("[E] Arranque: registro en cero; temporizador y watchdog activos.");
}

bool apply(uint8_t code, uint16_t ms) {
  if (!code) {
    stop();
    return true;
  }
  if (code == demo) {
    if (demoState != DemoState::idle) return false;
    stop();
    return startOriginal();
  }
  noInterrupts();
  const bool demoInProgress = demoState != DemoState::idle;
  if (demoInProgress && code == horn) cancelDemo();
  interrupts();
  if (demoInProgress) return code == horn;
  stop();
  delay(30);
  noInterrupts();
  const bool allowed = lease > 0;
  if (allowed) {
    remaining = ms / 10;
    active = code;
    write(code);
  }
  interrupts();
  return allowed;
}
}

class PhaseEControl {
  char nonce[33] = {};
  uint32_t seq = 0;
  bool locked = false;

  static void mac(const char* text, char* result) {
    br_hmac_key_context key;
    br_hmac_context context;
    unsigned char value[32];
    const char hex[] = "0123456789abcdef";
    br_hmac_key_init(&key, &br_sha256_vtable, IOT43_DEVICE_TOKEN, sizeof(IOT43_DEVICE_TOKEN) - 1);
    br_hmac_init(&context, &key, sizeof(value));
    br_hmac_update(&context, text, strlen(text));
    br_hmac_out(&context, value);
    for (size_t i = 0; i < sizeof(value); ++i) {
      result[i * 2] = hex[value[i] >> 4];
      result[i * 2 + 1] = hex[value[i] & 15];
    }
    result[64] = 0;
  }

  static bool hexId(const char* value) {
    return strlen(value) == 32 && strspn(value, "0123456789abcdef") == 32;
  }

  static bool duration(char kind, uint32_t code, uint32_t ms) {
    if (code == 0) return ms == 0 || (kind == 'd' && ms >= 30 && ms <= 12000);
    switch (code) {
      case 1: case 2: case 4: case 5: case 6: case 8: case 9: case 10:
        return kind == 'd' ? ms >= 30 && ms <= 12000 : ms >= 100 && ms <= 10000;
      case 64:
        return kind == 'm' && ms == PhaseEOutput::pulseTicks * 10;
      case 16: case 32: case 128:
        return ms >= 10 && ms <= 300;
      default:
        return false;
    }
  }

public:
  void disconnected() {
    PhaseEOutput::stop(true);
    PhaseEOutput::leaseFault = false;
    nonce[0] = 0;
    seq = 0;
  }

  void localStop() {
    locked = true;
    disconnected();
    Serial.println("[E] STOP local enclavado. Reinicia el ESP antes de volver a armar.");
  }

  bool receive(WebSocketsClient& socket, const uint8_t* data, size_t size) {
    if (locked || PhaseEOutput::leaseFault || size > 256) return false;
    JsonDocument json;
    if (deserializeJson(json, data, size)) return false;
    const char* payload = json["p"] | "";
    const char* signedMac = json["mac"] | "";
    if (strlen(payload) >= 160 || strlen(signedMac) != 64) return false;
    char expected[65];
    mac(payload, expected);
    uint8_t diff = 0;
    for (size_t i = 0; i < 64; ++i) diff |= expected[i] ^ signedMac[i];
    if (diff) return false;
    char fields[160];
    strcpy(fields, payload);
    char* tokens[8];
    char* rest = fields;
    for (char*& token : tokens) {
      token = strsep(&rest, "|");
      if (token == nullptr) return false;
    }
    if (rest || strlen(tokens[0]) != 1 || !hexId(tokens[1]) || !hexId(tokens[3])) return false;
    for (const auto index : {2, 4, 5, 6, 7}) {
      if (!tokens[index][0] || strspn(tokens[index], "0123456789") != strlen(tokens[index])) return false;
    }
    const char kind = tokens[0][0];
    const unsigned long next = strtoul(tokens[2], nullptr, 10);
    const unsigned long code = strtoul(tokens[4], nullptr, 10);
    const unsigned long ms = strtoul(tokens[5], nullptr, 10);
    const uint64_t issued = strtoull(tokens[6], nullptr, 10);
    const unsigned long ttl = strtoul(tokens[7], nullptr, 10);
    timeval wall;
    gettimeofday(&wall, nullptr);
    const uint64_t now = static_cast<uint64_t>(wall.tv_sec) * 1000 + wall.tv_usec / 1000;
    if (next != seq + 1 || ttl != 1500 || issued > now + 400 || now > issued + ttl) return false;
    if (!seq) {
      if (kind != 'n' || code || ms) return false;
      memcpy(nonce, tokens[1], sizeof(nonce));
    } else if (strcmp(nonce, tokens[1])) return false;
    seq = next;

    bool done = false;
    if (kind == 'n' && code == 0 && ms == 0) {
      PhaseEOutput::stop(true);
      done = true;
      Serial.println(PhaseEOutput::demoState == PhaseEOutput::DemoState::idle
          ? "[E] STOP firmado: salidas en cero." : "[E] STOP firmado: cancelacion solicitada.");
    } else if (kind == 's' && code == 0 && ms == 0) {
      PhaseEOutput::stop();
      done = true;
    } else if (kind == 'p' && code == 0 && ms == 0) {
      PhaseEOutput::stop(true);
      done = true;
    } else if (kind == 'k' && code == 0 && ms == 0) {
      noInterrupts();
      PhaseEOutput::lease = 105;
      interrupts();
      done = true;
    } else if ((kind == 'm' || kind == 'd') && duration(kind, code, ms)) {
      done = PhaseEOutput::apply(code, ms);
      if (done) Serial.printf("[E] Salida %lu aplicada; plazo %lu ms.\n", code, ms);
    }
    if (!done) PhaseEOutput::stop(true);
    char ack[128];
    snprintf(ack, sizeof(ack), "a|%s|%lu|%s|%lu|%s", nonce, next, tokens[3], code, done ? "ok" : "rechazado");
    mac(ack, expected);
    JsonDocument response;
    response["p"] = ack;
    response["mac"] = expected;
    String encoded;
    serializeJson(response, encoded);
    return socket.sendTXT(encoded) && done;
  }
};
