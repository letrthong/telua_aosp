#include "SpeedSensor.h"

namespace android {
namespace automotive {
namespace telemetry {

SpeedSensor::SpeedSensor(int32_t wheelRadiusMm)
    : BaseSensor(), mWheelRadiusMm(wheelRadiusMm), mLastPulseCount(42) {}

int32_t SpeedSensor::readRawValue() const {
    return mLastPulseCount + mOffset;
}

int32_t SpeedSensor::readSpeedKmh() {
    if (!isCalibrated()) {
        calibrate();
    }
    int32_t raw = readRawValue();
    return (raw * mWheelRadiusMm) / 100;
}

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
