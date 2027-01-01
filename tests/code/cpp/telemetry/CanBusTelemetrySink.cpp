#include "CanBusTelemetrySink.h"

namespace android {
namespace automotive {
namespace telemetry {

CanBusTelemetrySink::CanBusTelemetrySink(int32_t channelId)
    : mChannelId(channelId), mPendingFrames(0) {}

bool CanBusTelemetrySink::writeMetric(const std::string& key, int32_t value) {
    int32_t frameId = encodeFrame(key, value);
    mPendingFrames++;
    return transmitFrame(frameId);
}

bool CanBusTelemetrySink::flush() {
    if (mPendingFrames <= 0) {
        return true;
    }
    bool ok = transmitFrame(mChannelId);
    mPendingFrames = 0;
    return ok;
}

int32_t CanBusTelemetrySink::encodeFrame(const std::string& key, int32_t value) const {
    return static_cast<int32_t>(key.size()) + value + mChannelId;
}

bool CanBusTelemetrySink::transmitFrame(int32_t frameId) {
    return frameId >= 0;
}

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
