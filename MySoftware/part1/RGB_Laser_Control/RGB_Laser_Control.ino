// part1：三路 RGB 激光 PWM 控制（Arduino Uno/Nano）
// 与 part1/新建 文本文档.txt 中的代码一致，Arduino IDE 可直接打开本文件上传。
//
// 接线：D9 = R，D10 = G，D11 = B（三路都必须支持 PWM 的引脚）
// 串口：9600 baud
// 命令：电脑发送 "R G B\n"，三个整数 0~255，空格分隔
// 回复："✅ 已设置： R=... , G=... , B=..."

#define R_PIN 9
#define G_PIN 10
#define B_PIN 11

String inputLine = "";   // 用来缓存一整行串口输入

void setup() {
  pinMode(R_PIN, OUTPUT);
  pinMode(G_PIN, OUTPUT);
  pinMode(B_PIN, OUTPUT);

  // 上电默认全灭，安全
  analogWrite(R_PIN, 0);
  analogWrite(G_PIN, 0);
  analogWrite(B_PIN, 0);

  Serial.begin(9600);
  Serial.println("=== RGB激光调色程序 ===");
  Serial.println("格式：输入 R G B，范围0~255，空格隔开，回车");
  Serial.println("示例：255 127 0");
}

void loop() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (inputLine.length() > 0) {
        int r = 0, g = 0, b = 0;
        int parsed = sscanf(inputLine.c_str(), "%d %d %d", &r, &g, &b);

        if (parsed == 3) {
          r = constrain(r, 0, 255);
          g = constrain(g, 0, 255);
          b = constrain(b, 0, 255);

          analogWrite(R_PIN, r);
          analogWrite(G_PIN, g);
          analogWrite(B_PIN, b);

          Serial.print("✅ 已设置： R=");
          Serial.print(r);
          Serial.print(" , G=");
          Serial.print(g);
          Serial.print(" , B=");
          Serial.println(b);
        }
        inputLine = "";  // 清空缓存，等待下一次输入
      }
    } else {
      inputLine += c;
    }
  }
}
