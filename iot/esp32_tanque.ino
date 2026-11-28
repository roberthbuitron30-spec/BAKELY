// BAKELY · ejemplo de firmware ESP32 para un tanque de fermentación.
// ESTADO: plantilla NO probada con hardware. Calibre cada sensor contra un instrumento
// de referencia antes de marcar el equipo como «sensor verificado» en BAKELY.
//
// Envía por HTTP a /api/iot/lecturas/ con la cabecera X-Device-Key.
#include <WiFi.h>
#include <HTTPClient.h>
#include <OneWire.h>
#include <DallasTemperature.h>

const char* WIFI_SSID = "RED_PLANTA";
const char* WIFI_PASS = "CLAVE";
const char* URL = "https://bakely.upec.edu.ec/api/iot/lecturas/";
const char* DEVICE_KEY = "cambia-esta-clave-iot";
const char* DISPOSITIVO = "ESP32-FER-01";

OneWire bus(4);
DallasTemperature ds18b20(&bus);
const int PIN_PH = 34;  // sonda pH analógica con módulo acondicionador

float leerPH() {
  // Ajuste pendiente y ordenada con soluciones tampón 4,00 y 7,00.
  float v = analogRead(PIN_PH) * 3.3 / 4095.0;
  return 7.0 + (2.5 - v) * 3.5;
}

void setup() {
  Serial.begin(115200);
  ds18b20.begin();
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) delay(500);
}

void loop() {
  ds18b20.requestTemperatures();
  float t = ds18b20.getTempCByIndex(0);
  float ph = leerPH();
  String cuerpo = String("[{\"dispositivo\":\"") + DISPOSITIVO + "\",\"variable\":\"TEMP\",\"valor\":" + String(t, 2) +
                  "},{\"dispositivo\":\"" + DISPOSITIVO + "\",\"variable\":\"PH\",\"valor\":" + String(ph, 2) + "}]";
  if (WiFi.status() == WL_CONNECTED) {
    HTTPClient http;
    http.begin(URL);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-Device-Key", DEVICE_KEY);
    int codigo = http.POST(cuerpo);
    Serial.printf("HTTP %d\n", codigo);
    http.end();
  }
  delay(60000);
}
