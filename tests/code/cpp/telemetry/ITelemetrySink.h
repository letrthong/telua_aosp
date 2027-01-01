#pragma once

#include <cstdint>
#include <string>

namespace android {
namespace automotive {
namespace telemetry {

class ITelemetrySink {
public:
    virtual ~ITelemetrySink() = default;
    virtual bool writeMetric(const std::string& key, int32_t value) = 0;
    virtual bool flush() = 0;
};

}  // namespace telemetry
}  // namespace automotive
}  // namespace android
