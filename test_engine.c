#include <locale.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "engine.h"

#define SINK "alsa_output.pci-0000_00_1f.3.analog-stereo"

static int failures;

#define CHECK(cond) do { \
	if (!(cond)) { \
		fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #cond); \
		failures++; \
	} \
} while (0)

static int count(const char *hay, const char *needle)
{
	int n = 0;

	for (const char *p = hay; (p = strstr(p, needle)) != NULL; p += strlen(needle))
		n++;
	return n;
}

static gboolean near(double a, double b)
{
	return fabs(a - b) < 1e-9;
}

static JsonNode *load(const char *path)
{
	JsonParser *parser = json_parser_new();
	JsonNode *root;
	GError *err = NULL;

	if (!json_parser_load_from_file(parser, path, &err)) {
		fprintf(stderr, "не прочитал %s: %s\n", path, err->message);
		g_clear_error(&err);
		g_object_unref(parser);
		return NULL;
	}
	root = json_node_copy(json_parser_get_root(parser));
	g_object_unref(parser);
	return root;
}

int main(int argc, char **argv)
{
	char buf[NUM_MAX];
	State st;
	GError *err = NULL;
	char *fragment;
	JsonNode *root;
	JsonArray *objs;
	double room, decay, value;

	if (argc < 2) {
		fprintf(stderr, "укажите файл с pw-dump: %s tests/dump.json\n", argv[0]);
		return 2;
	}
	/* Под русской локалью числа для PipeWire не должны получить запятую. */
	if (setlocale(LC_ALL, "ru_RU.UTF-8") == NULL)
		fprintf(stderr, "локаль ru_RU.UTF-8 не установлена, проверка локали пропущена\n");

	num_to(buf, sizeof buf, 3);
	CHECK(strcmp(buf, "3.0") == 0);
	num_to(buf, sizeof buf, -0.0);
	CHECK(strcmp(buf, "0.0") == 0);
	num_to(buf, sizeof buf, 1.41);
	CHECK(strcmp(buf, "1.41") == 0);
	num_to(buf, sizeof buf, 0.25);
	CHECK(strcmp(buf, "0.25") == 0);
	num_to(buf, sizeof buf, 16000);
	CHECK(strcmp(buf, "16000.0") == 0);

	room_params(0, &room, &decay);
	CHECK(room == 0.0 && near(decay, 0.4));
	room_params(100, &room, &decay);
	CHECK(room == 5.0 && near(decay, 6.0));
	CHECK(near(room_pct_from_decay(2.64), 40.0));

	state_defaults(&st);
	CHECK(near(st.amount_pct, 25.0) && near(st.room_pct, 40.0));
	fragment = build_fragment(SINK, &st, &err);
	CHECK(fragment != NULL);
	if (fragment != NULL) {
		CHECK(count(fragment, "bq_peaking") == 10);
		CHECK(strstr(fragment, "http://calf.sourceforge.net/plugins/Reverb") != NULL);
		CHECK(strstr(fragment, "\"amount\" = 0.25") != NULL);
		CHECK(strstr(fragment, "\"room_size\" = 2.0") != NULL);
		CHECK(count(fragment, "node.name = \"" SINK "\"") == 2);
		CHECK(strstr(fragment, "filter.smart.after = [ \"live-music-reverb\" ]") != NULL);
		CHECK(strstr(fragment, "filter.smart.before = [ \"live-music-eq\" ]") != NULL);
		CHECK(strstr(fragment, "node.target") == NULL);
		CHECK(strstr(fragment, "{ output = \"b1:Out\" input = \"b2:In\" }") != NULL);
		CHECK(strstr(fragment, "{ output = \"b9:Out\" input = \"b10:In\" }") != NULL);
		CHECK(strstr(fragment, "# live-music:") == fragment);
		g_free(fragment);
	}

	{
		char *bad = build_fragment("bad\"name", &st, &err);

		CHECK(bad == NULL); /* имя выхода с кавычкой не должно попасть в конфиг */
		g_free(bad);
		g_clear_error(&err);
	}

	root = load(argv[1]);
	if (root == NULL)
		return 1;
	objs = json_node_get_array(root);
	CHECK(node_id(objs, EQ_IN) == 41);
	CHECK(node_id(objs, VERB_IN) == 42);
	CHECK(control_value(objs, 41, "b1:Gain", &value) && near(value, 3.5));
	CHECK(control_value(objs, 41, "b2:Gain", &value) && near(value, -2.0));
	CHECK(control_value(objs, 41, "b10:Gain", &value) && near(value, 0.0));
	CHECK(control_value(objs, 42, "verb:decay_time", &value) && near(value, 2.64));
	CHECK(!control_value(objs, 41, "b11:Gain", NULL));
	{
		char *sink = default_sink(objs, &err);

		CHECK(sink != NULL && strcmp(sink, SINK) == 0);
		g_free(sink);
		g_clear_error(&err);
	}
	{
		char *links = links_text(objs);

		CHECK(strcmp(links, EQ_IN ":output_FL -> " VERB_IN ":playback_FL\n") == 0);
		g_free(links);
	}
	json_node_unref(root);

	if (failures > 0) {
		fprintf(stderr, "%d проверок провалено\n", failures);
		return 1;
	}
	printf("все проверки прошли\n");
	return 0;
}
