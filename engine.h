/* live-music: EQ + реверб для всего системного звука через PipeWire smart-фильтры. */
#ifndef ENGINE_H
#define ENGINE_H

#include <glib.h>
#include <json-glib/json-glib.h>

#define BAND_N 10
extern const int band_freq[BAND_N];

#define GAIN_MIN (-12.0)
#define GAIN_MAX 12.0

#define NUM_MAX 32

#define EQ_IN "effect_input.live-music-eq"
#define VERB_IN "effect_input.live-music-reverb"

typedef struct {
	double gains[BAND_N];
	double amount_pct;
	double room_pct;
} State;

/* Число для SPA-JSON: всегда с десятичной точкой, не зависит от локали. */
void num_to(char *buf, gsize size, double v);
void room_params(double pct, double *room_size, double *decay);
double room_pct_from_decay(double decay);
char *build_fragment(const char *target, const State *st, GError **err);

void state_defaults(State *st);
void state_load(State *st);
gboolean state_save(const State *st, GError **err);

gboolean preflight(GError **err);
JsonNode *pw_dump(GError **err);
char *default_sink(JsonArray *objs, GError **err);
int node_id(JsonArray *objs, const char *name);
gboolean control_value(JsonArray *objs, int id, const char *key, double *value);
char *links_text(JsonArray *objs);

gboolean chain_start(const State *st, int *eq_id, int *verb_id, GError **err);
void chain_stop(void);
gboolean set_gains(int node_id, const double *gains, GError **err);
gboolean set_reverb(int node_id, double amount_pct, double room_pct, GError **err);
gboolean set_bypass(int eq_id, int verb_id, gboolean on, GError **err);
int cmd_check(void);

#endif
