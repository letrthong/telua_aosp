#include "BaseSensor.h"

namespace android {
namespace automotive {
namespace telemetry {

BaseSensor::BaseSensor() : mCalibrated(false), mOffset(0) {}

bool BaseSensor::isCalibrated() const {
    return mCalibrated;
}

void BaseSensor::calibrate() {
    mOffset = 0;
    mCalibrated = true;
}

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
