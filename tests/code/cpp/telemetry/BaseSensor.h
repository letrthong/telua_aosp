#pragma once

#include <cstdint>

namespace android {
namespace automotive {
namespace telemetry {

class BaseSensor {
public:
    BaseSensor();
    virtual ~BaseSensor() = default;

    bool isCalibrated() const;
    void calibrate();
    virtual int32_t readRawValue() const = 0;

protected:
    bool mCalibrated;
    int32_t mOffset;
};

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
