#include <cassert>
#include "dereg-release-gate.hpp"
int main() {
    nr::ue::DeregReleaseGate gate;
    assert(!gate.waiting()); // ordinary initial attach
    gate.accepted(true, true);
    assert(gate.waiting()); // accept before old release: must not send registration
    gate.released();
    assert(!gate.waiting()); // release unlocks immediately
    gate.released();
    gate.accepted(true, false);
    assert(!gate.waiting()); // release before accept: already idle
    gate.accepted(false, true);
    assert(!gate.waiting()); // disable-5g/switch-off not intercepted
    gate.accepted(true, true);
    assert(gate.waiting()); // absent release must never silently unlock
    using Clock = std::chrono::steady_clock;
    const auto start = Clock::time_point{};
    gate.accepted(true, true, start);
    assert(!gate.reportTimeout(start + std::chrono::seconds(4)));
    assert(gate.reportTimeout(start + std::chrono::seconds(5)));
    assert(!gate.reportTimeout(start + std::chrono::seconds(6)));
    assert(gate.waiting()); // timeout reports failure, never silently sends
    gate.released();
    assert(!gate.reportTimeout(start + std::chrono::seconds(7)));
    gate.accepted(true, true);
    assert(gate.waiting()); // next cycle re-arms correctly
}
