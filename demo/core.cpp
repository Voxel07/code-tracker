#include "core.hpp"

namespace {
#ifdef TRAIL_MODE
int read_contour_map() {
    return 2;
}
#else
int read_street_map() {
    return 1;
}
#endif
}

int read_route() {
#ifdef TRAIL_MODE
    return read_contour_map();
#else
    return read_street_map();
#endif
}
