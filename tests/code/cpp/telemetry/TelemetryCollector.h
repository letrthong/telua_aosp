#pragma once

#include "ITelemetrySink.h"
#include "SpeedSensor.h"

#include <cstdint>
#include <memory>

namespace android {
namespace automotive {
namespace telemetry {

class TelemetryCollector {
public:
    TelemetryCollector(std::shared_ptr<SpeedSensor> speedSensor,
                       std::shared_ptr<ITelemetrySink> sink);
    ~TelemetryCollector() = default;

    bool collectAndPublish();
    bool validateReading(int32_t speedKmh) const;

private:
    std::shared_ptr<SpeedSensor> mSpeedSensor;
    std::shared_ptr<ITelemetrySink> mSink;
    int32_t mMaxAllowedKmh;
};

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
