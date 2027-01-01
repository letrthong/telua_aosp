#pragma once

#include <atomic>
#include <cstdint>
#include <string>

namespace android {
namespace hardware {
namespace automotive {
namespace vhal {

struct VhalZoneState {
    int32_t zoneId;
    int32_t gainDb;
    bool muted;
};

class VhalPropertyClient {
public:
    explicit VhalPropertyClient(const std::string& serviceName);
    ~VhalPropertyClient() = default;

    bool connect();
    bool writeAudioGain(int32_t zoneId, int32_t gainDb);
    VhalZoneState readZoneState(int32_t zoneId) const;
    bool isConnected() const;

private:
    std::string mServiceName;
    std::atomic<bool> mConnected;
    int32_t mLastZoneId;
    int32_t mLastGainDb;
};

}  // namespace vhal
}  // namespace automotive
}  // namespace hardware
}  // namespace android
