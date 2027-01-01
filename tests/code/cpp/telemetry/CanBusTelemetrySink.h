#pragma once

#include "ITelemetrySink.h"

#include <cstdint>
#include <string>

namespace android {
namespace automotive {
namespace telemetry {

class CanBusTelemetrySink : public ITelemetrySink {
public:
    explicit CanBusTelemetrySink(int32_t channelId);
    ~CanBusTelemetrySink() override = default;

    bool writeMetric(const std::string& key, int32_t value) override;
    bool flush() override;

private:
    int32_t encodeFrame(const std::string& key, int32_t value) const;
    bool transmitFrame(int32_t frameId);

    int32_t mChannelId;
    int32_t mPendingFrames;
};

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
