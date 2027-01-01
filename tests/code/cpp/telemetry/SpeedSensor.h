#pragma once

#include "BaseSensor.h"

#include <cstdint>

namespace android {
namespace automotive {
namespace telemetry {

class SpeedSensor : public BaseSensor {
public:
    explicit SpeedSensor(int32_t wheelRadiusMm);
    ~SpeedSensor() override = default;

    int32_t readRawValue() const override;
    int32_t readSpeedKmh();

private:
    int32_t mWheelRadiusMm;
    int32_t mLastPulseCount;
};

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
