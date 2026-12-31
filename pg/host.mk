DIR ?= .pg/host
CC = cc
SRC := $(wildcard .pg/port/*.c) $(wildcard pg/*.c)
OBJS := $(addprefix $(DIR)/,$(notdir $(SRC:.c=.o)))
VPATH = .pg/port pg
CPPFLAGS = -I.pg/port/include -I.pg/port -Ipg
CFLAGS = -std=gnu17 -Os -g -fno-strict-aliasing -fwrapv -fdata-sections -ffunction-sections -MMD $(SAN)
LDFLAGS = $(if $(filter Darwin,$(shell uname)),-Wl$(comma)-dead_strip,-Wl$(comma)--gc-sections) $(SAN)
comma := ,
$(DIR)/pg: $(OBJS)
	$(CC) $(LDFLAGS) $^ -lm -o $@
$(DIR)/%.o: %.c
	@mkdir -p $(DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@
-include $(OBJS:.o=.d)
