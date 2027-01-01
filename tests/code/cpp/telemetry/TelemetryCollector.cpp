#include "TelemetryCollector.h"

namespace android {
namespace automotive {
namespace telemetry {

TelemetryCollector::TelemetryCollector(std::shared_ptr<SpeedSensor> speedSensor,
                                       std::shared_ptr<ITelemetrySink> sink)
    : mSpeedSensor(std::move(speedSensor)),
      mSink(std::move(sink)),
      mMaxAllowedKmh(260) {}

bool TelemetryCollector::collectAndPublish() {
    if (!mSpeedSensor || !mSink) {
        return false;
    }
    int32_t speedKmh = mSpeedSensor->readSpeedKmh();
    if (!validateReading(speedKmh)) {
        return false;
    }
    if (!mSink->writeMetric("vehicle.speed", speedKmh)) {
        return false;
    }
    return mSink->flush();
}

bool TelemetryCollector::validateReading(int32_t speedKmh) const {
    return speedKmh >= 0 && speedKmh <= mMaxAllowedKmh;
}

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
