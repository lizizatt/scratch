#pragma once

#include "../propmaker_cues.h"

// Waveshare ESP32-S3-Touch-LCD-7 (800x480 RGB panel, GT911 touch, CH422G IO expander)
// Nearly every GPIO is consumed by the RGB panel, so the build uses the board's headers:
//   I2C header    -> GPIO8/9 (shared with CH422G @0x20-0x27/0x30-0x3F and GT911 @0x5D)
//   Sensor AD hdr -> GPIO6
//   UART header   -> GPIO43/44
//
// The Propmaker RP2040 feather (lights + speaker) is a third device teed
// onto the same I2C header wires as a slave at PROPMAKER_I2C_ADDR -- see
// propmaker_cues.h and propmaker_feather/.

#define LCD_W 800
#define LCD_H 480

// On-board I2C bus (CH422G + touch + external I2C header)
#define PIN_I2C_SDA 8
#define PIN_I2C_SCL 9

// CH422G (IO expander) I2C commands/addresses
#define CH422G_SYS_ADDR 0x24  // system parameter register
#define CH422G_OUT_ADDR 0x38  // IO0-7 output register
// Output bits: EXIO1=TP_RST, EXIO2=LCD backlight (DISP), EXIO3=LCD_RST, EXIO4=SD_CS, EXIO5=USB_SEL (low = USB)
#define CH422G_OUT_VALUE 0x0F

// Joystick: X/Y read through an ADS1115 (0x48) on the I2C header; button on the Sensor AD header
#define ADS1115_ADDR 0x48
#define ADS_CH_X 0
#define ADS_CH_Y 1
#define PIN_JOY_SW 6

// PN532 (I2C address 0x24 collides with the CH422G, so it gets its own bus on the UART header pins)
#define PIN_NFC_SDA 43
#define PIN_NFC_SCL 44
