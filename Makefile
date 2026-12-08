# =============================================================================
# Makefile -- TAGE+TM single architecture (P3c_sweet7b__sel_m2)
#
#   make            -> ./cbp        (closed loop, TAGE_TM_CLOSED_LOOP=1)
#   make shadow     -> ./cbp_shadow (shadow reference, TAGE_TM_CLOSED_LOOP=0)
#   make clean      -> removes build/, cbp, cbp_shadow and the simulator lib
#
# Objects are kept in per-mode directories (build/closed_loop, build/shadow)
# and header dependencies are tracked with -MMD -MP, so touching a header
# rebuilds exactly what depends on it -- no "make clean or you get stale
# results" trap here.
# =============================================================================

CXX      ?= g++
OPT      ?= -O3
BASE     := -std=c++17 $(OPT) -I. -Isrc -Wall -Wextra -Wno-unused-parameter -MMD -MP
LIBS     := -L./lib -lcbp -lz

SRCS     := $(wildcard src/*.cc)
CL_DIR   := build/closed_loop
SH_DIR   := build/shadow
CL_OBJ   := $(patsubst src/%.cc,$(CL_DIR)/%.o,$(SRCS))
SH_OBJ   := $(patsubst src/%.cc,$(SH_DIR)/%.o,$(SRCS))

.PHONY: all shadow clean lib

all: cbp
shadow: cbp_shadow

lib lib/libcbp.a:
	$(MAKE) -C lib
	@test -f lib/libcbp.a

cbp: $(CL_OBJ) lib/libcbp.a
	$(CXX) $(OPT) -o $@ $(CL_OBJ) $(LIBS)

cbp_shadow: $(SH_OBJ) lib/libcbp.a
	$(CXX) $(OPT) -o $@ $(SH_OBJ) $(LIBS)

$(CL_DIR)/%.o: src/%.cc
	@mkdir -p $(dir $@)
	$(CXX) $(BASE) -DTAGE_TM_CLOSED_LOOP=1 -c $< -o $@

$(SH_DIR)/%.o: src/%.cc
	@mkdir -p $(dir $@)
	$(CXX) $(BASE) -DTAGE_TM_CLOSED_LOOP=0 -c $< -o $@

-include $(CL_OBJ:.o=.d) $(SH_OBJ:.o=.d)

clean:
	rm -rf build cbp cbp_shadow
	$(MAKE) -C lib clean
