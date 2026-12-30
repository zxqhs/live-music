#include <gtk/gtk.h>

#include "engine.h"

typedef struct {
	GtkWidget *window;
	GtkWidget *value[BAND_N];
	GtkWidget *gain[BAND_N];
	GtkWidget *amount;
	GtkWidget *room;
	GtkWidget *bypass;
	GtkWidget *status;
	guint flush;
	gboolean eq_dirty;
	gboolean verb_dirty;
	int eq_id;
	int verb_id;
} Gui;

/* GTK 4 no longer has gtk_main()/gtk_main_quit(): we run the loop ourselves. */
static GMainLoop *loop;

static void show_status(Gui *g, const char *msg)
{
	gtk_label_set_text(GTK_LABEL(g->status), msg);
	gtk_widget_set_visible(g->status, TRUE);
}

static void hide_status(Gui *g)
{
	gtk_widget_set_visible(g->status, FALSE);
}

static void report(Gui *g, const char *what, GError **err)
{
	char *msg = g_strdup_printf("%s: %s", what, (*err)->message);

	show_status(g, msg);
	g_free(msg);
	g_clear_error(err);
}

static void set_value_text(Gui *g, int band, double v)
{
	char text[32];

	g_snprintf(text, sizeof text, "%+.1f", v);
	gtk_label_set_text(GTK_LABEL(g->value[band]), text);
}

static gboolean flush_pending(gpointer data)
{
	Gui *g = data;
	GError *err = NULL;
	gboolean ok = TRUE;

	g->flush = 0;
	if (g->eq_dirty) {
		double gains[BAND_N];

		for (int i = 0; i < BAND_N; i++)
			gains[i] = gtk_range_get_value(GTK_RANGE(g->gain[i]));
		g->eq_dirty = FALSE;
		if (!set_gains(g->eq_id, gains, &err)) {
			report(g, "Could not change the sound", &err);
			ok = FALSE;
		}
	}
	if (g->verb_dirty) {
		g->verb_dirty = FALSE;
		if (ok && !set_reverb(g->verb_id, gtk_range_get_value(GTK_RANGE(g->amount)),
				      gtk_range_get_value(GTK_RANGE(g->room)), &err)) {
			report(g, "Could not change the reverb", &err);
			ok = FALSE;
		}
	}
	if (ok)
		hide_status(g);
	return G_SOURCE_REMOVE;
}

static void schedule_flush(Gui *g)
{
	if (g->flush == 0)
		g->flush = g_timeout_add(60, flush_pending, g);
}

static void on_gain(GtkRange *range, gpointer data)
{
	Gui *g = data;
	int band = GPOINTER_TO_INT(g_object_get_data(G_OBJECT(range), "band"));

	set_value_text(g, band, gtk_range_get_value(range));
	g->eq_dirty = TRUE;
	schedule_flush(g);
}

static void on_reverb(GtkRange *range, gpointer data)
{
	Gui *g = data;

	(void)range;
	g->verb_dirty = TRUE;
	schedule_flush(g);
}

static void on_bypass(GObject *sw, GParamSpec *pspec, gpointer data)
{
	Gui *g = data;
	gboolean on = gtk_switch_get_active(GTK_SWITCH(sw));
	GError *err = NULL;

	(void)pspec;
	if (set_bypass(g->eq_id, g->verb_id, on, &err)) {
		hide_status(g);
		return;
	}
	report(g, "Could not toggle effects", &err);
	g_signal_handlers_block_by_func(sw, G_CALLBACK(on_bypass), g);
	gtk_switch_set_active(GTK_SWITCH(sw), !on);
	g_signal_handlers_unblock_by_func(sw, G_CALLBACK(on_bypass), g);
}

static void on_stop(GtkButton *button, gpointer data)
{
	Gui *g = data;

	(void)button;
	gtk_window_close(GTK_WINDOW(g->window));
}

static gboolean on_close(GtkWindow *window, gpointer data)
{
	Gui *g = data;
	State st;
	GError *err = NULL;

	for (int i = 0; i < BAND_N; i++)
		st.gains[i] = gtk_range_get_value(GTK_RANGE(g->gain[i]));
	st.amount_pct = gtk_range_get_value(GTK_RANGE(g->amount));
	st.room_pct = gtk_range_get_value(GTK_RANGE(g->room));
	chain_stop();
	if (!state_save(&st, &err)) {
		g_printerr("%s\n", err->message); /* the window is already closing, nowhere to show it */
		g_clear_error(&err);
	}
	gtk_window_destroy(window);
	g_main_loop_quit(loop);
	return TRUE;
}

static void heading(GtkWidget *box, const char *text)
{
	GtkWidget *label = gtk_label_new(NULL);

	gtk_label_set_markup(GTK_LABEL(label), text);
	gtk_box_append(GTK_BOX(box), label);
}

static void build_window(Gui *g, const State *st)
{
	GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 8);
	GtkWidget *eq = gtk_grid_new();
	GtkWidget *reverb = gtk_grid_new();
	GtkWidget *bottom = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
	GtkWidget *spacer;
	GtkWidget *button;

	gtk_widget_set_margin_start(box, 10);
	gtk_widget_set_margin_end(box, 10);
	gtk_widget_set_margin_top(box, 10);
	gtk_widget_set_margin_bottom(box, 10);
	gtk_grid_set_column_spacing(GTK_GRID(eq), 4);
	gtk_grid_set_row_spacing(GTK_GRID(eq), 4);
	gtk_grid_set_column_homogeneous(GTK_GRID(eq), TRUE);

	heading(box, "<b>Equalizer (dB)</b>");
	for (int i = 0; i < BAND_N; i++) {
		char freq[8], name[32];
		GtkWidget *freq_label;

		g->value[i] = gtk_label_new(NULL);
		set_value_text(g, i, st->gains[i]);
		gtk_label_set_width_chars(GTK_LABEL(g->value[i]), 5); /* room for "+12,0", keeps the homogeneous grid width fixed */
		gtk_widget_set_halign(g->value[i], GTK_ALIGN_CENTER);
		g->gain[i] = gtk_scale_new_with_range(GTK_ORIENTATION_VERTICAL,
						      GAIN_MIN, GAIN_MAX, 0.1);
		gtk_scale_set_draw_value(GTK_SCALE(g->gain[i]), FALSE);
		gtk_scale_add_mark(GTK_SCALE(g->gain[i]), 0.0, GTK_POS_LEFT, NULL);
		gtk_range_set_inverted(GTK_RANGE(g->gain[i]), TRUE); /* top is +dB, bottom is -dB */
		gtk_widget_set_size_request(g->gain[i], -1, 180);
		gtk_widget_set_halign(g->gain[i], GTK_ALIGN_CENTER);
		gtk_widget_set_valign(g->gain[i], GTK_ALIGN_FILL);
		gtk_range_set_value(GTK_RANGE(g->gain[i]), st->gains[i]);
		if (i == BAND_N - 1)
			g_strlcpy(freq, "16k", sizeof freq);
		else
			g_snprintf(freq, sizeof freq, "%d", band_freq[i]);
		g_snprintf(name, sizeof name, "Band %d Hz", band_freq[i]);
		gtk_accessible_update_property(GTK_ACCESSIBLE(g->gain[i]),
					       GTK_ACCESSIBLE_PROPERTY_LABEL, name, -1);
		g_object_set_data(G_OBJECT(g->gain[i]), "band", GINT_TO_POINTER(i));
		g_signal_connect(g->gain[i], "value-changed", G_CALLBACK(on_gain), g);
		gtk_grid_attach(GTK_GRID(eq), g->value[i], i, 0, 1, 1);
		gtk_grid_attach(GTK_GRID(eq), g->gain[i], i, 1, 1, 1);
		freq_label = gtk_label_new(freq);
		gtk_widget_set_halign(freq_label, GTK_ALIGN_CENTER);
		gtk_grid_attach(GTK_GRID(eq), freq_label, i, 2, 1, 1);
	}
	/* Bass / Mids / Treble span their bands: 31-125, 250-2000, 4000-16k. */
	{
		GtkWidget *bass = gtk_label_new("Bass");
		GtkWidget *mids = gtk_label_new("Mids");
		GtkWidget *treble = gtk_label_new("Treble");

		gtk_widget_set_halign(bass, GTK_ALIGN_CENTER);
		gtk_widget_set_halign(mids, GTK_ALIGN_CENTER);
		gtk_widget_set_halign(treble, GTK_ALIGN_CENTER);
		gtk_grid_attach(GTK_GRID(eq), bass, 0, 3, 3, 1);
		gtk_grid_attach(GTK_GRID(eq), mids, 3, 3, 4, 1);
		gtk_grid_attach(GTK_GRID(eq), treble, 7, 3, 3, 1);
	}
	gtk_box_append(GTK_BOX(box), eq);

	heading(box, "<b>Reverb (echo)</b>");
	gtk_widget_set_margin_top(reverb, 4);
	gtk_widget_set_hexpand(reverb, TRUE);
	gtk_grid_set_column_spacing(GTK_GRID(reverb), 8);
	gtk_grid_set_row_spacing(GTK_GRID(reverb), 4);
	g->amount = gtk_scale_new_with_range(GTK_ORIENTATION_HORIZONTAL, 0, 100, 1);
	gtk_scale_set_digits(GTK_SCALE(g->amount), 0);
	gtk_scale_set_draw_value(GTK_SCALE(g->amount), TRUE);
	gtk_widget_set_hexpand(g->amount, TRUE);
	gtk_range_set_value(GTK_RANGE(g->amount), st->amount_pct);
	gtk_accessible_update_property(GTK_ACCESSIBLE(g->amount),
				       GTK_ACCESSIBLE_PROPERTY_LABEL, "Reverb, effect strength", -1);
	g_signal_connect(g->amount, "value-changed", G_CALLBACK(on_reverb), g);

	g->room = gtk_scale_new_with_range(GTK_ORIENTATION_HORIZONTAL, 0, 100, 1);
	gtk_scale_set_digits(GTK_SCALE(g->room), 0);
	gtk_scale_set_draw_value(GTK_SCALE(g->room), TRUE);
	gtk_widget_set_hexpand(g->room, TRUE);
	gtk_range_set_value(GTK_RANGE(g->room), st->room_pct);
	gtk_accessible_update_property(GTK_ACCESSIBLE(g->room),
				       GTK_ACCESSIBLE_PROPERTY_LABEL, "Reverb, room size", -1);
	g_signal_connect(g->room, "value-changed", G_CALLBACK(on_reverb), g);

	gtk_grid_attach(GTK_GRID(reverb), gtk_label_new("Effect strength"), 0, 0, 1, 1);
	gtk_grid_attach(GTK_GRID(reverb), g->amount, 1, 0, 1, 1);
	gtk_grid_attach(GTK_GRID(reverb), gtk_label_new("Room size"), 0, 1, 1, 1);
	gtk_grid_attach(GTK_GRID(reverb), g->room, 1, 1, 1, 1);
	gtk_box_append(GTK_BOX(box), reverb);

	gtk_widget_set_margin_top(bottom, 4);
	gtk_widget_set_hexpand(bottom, TRUE);
	g->bypass = gtk_switch_new();
	gtk_widget_set_valign(g->bypass, GTK_ALIGN_CENTER);
	gtk_accessible_update_property(GTK_ACCESSIBLE(g->bypass),
				       GTK_ACCESSIBLE_PROPERTY_LABEL, "Turn effects off", -1);
	g_signal_connect(g->bypass, "notify::active", G_CALLBACK(on_bypass), g);
	gtk_box_append(GTK_BOX(bottom), g->bypass);
	gtk_box_append(GTK_BOX(bottom), gtk_label_new("Turn effects off"));
	spacer = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
	gtk_widget_set_hexpand(spacer, TRUE);
	gtk_box_append(GTK_BOX(bottom), spacer);
	button = gtk_button_new_with_label("Stop and close");
	g_signal_connect(button, "clicked", G_CALLBACK(on_stop), g);
	gtk_box_append(GTK_BOX(bottom), button);
	gtk_box_append(GTK_BOX(box), bottom);

	g->status = gtk_label_new(NULL);
	gtk_label_set_wrap(GTK_LABEL(g->status), TRUE);
	gtk_label_set_xalign(GTK_LABEL(g->status), 0);
	gtk_widget_set_visible(g->status, FALSE);
	gtk_box_append(GTK_BOX(box), g->status);

	g->window = gtk_window_new();
	gtk_window_set_title(GTK_WINDOW(g->window), "live-music");
	/* Fixed size: niri floats non-resizable windows instead of tiling them. */
	gtk_window_set_resizable(GTK_WINDOW(g->window), FALSE);
	gtk_window_set_child(GTK_WINDOW(g->window), box);
	g_signal_connect(g->window, "close-request", G_CALLBACK(on_close), g);
}

static void run_gui(int eq_id, int verb_id, const State *st)
{
	Gui g = {0};

	g.eq_id = eq_id;
	g.verb_id = verb_id;
	build_window(&g, st);
	gtk_window_present(GTK_WINDOW(g.window));
	loop = g_main_loop_new(NULL, FALSE);
	g_main_loop_run(loop);
	g_main_loop_unref(loop);
	loop = NULL;
}

static void usage(void)
{
	g_print("live-music: EQ and reverb for all sound (PipeWire)\n"
		"  --check                  check the tools, output and chain, changing nothing\n"
		"  --stop                   stop the chain and remove the config\n"
		"  --print-fragment OUTPUT  print the chain config for the given output\n");
}

int main(int argc, char **argv)
{
	const char *print_sink = NULL;
	gboolean check = FALSE, stop = FALSE;
	State st;
	GError *err = NULL;
	int eq_id, verb_id;

	for (int i = 1; i < argc; i++) {
		if (g_strcmp0(argv[i], "--check") == 0)
			check = TRUE;
		else if (g_strcmp0(argv[i], "--stop") == 0)
			stop = TRUE;
		else if (g_strcmp0(argv[i], "--print-fragment") == 0 && i + 1 < argc)
			print_sink = argv[++i];
		else if (g_strcmp0(argv[i], "--help") == 0) {
			usage();
			return 0;
		} else {
			g_printerr("Unknown argument %s. See --help.\n", argv[i]);
			return 2;
		}
	}
	if (print_sink != NULL) {
		char *fragment;

		state_load(&st);
		if ((fragment = build_fragment(print_sink, &st, &err)) == NULL) {
			g_printerr("%s\n", err->message);
			return 1;
		}
		g_print("%s", fragment);
		g_free(fragment);
		return 0;
	}
	if (stop) {
		chain_stop();
		g_print("Chain stopped, config removed. Sound goes direct.\n");
		return 0;
	}
	if (check)
		return cmd_check();

	state_load(&st);
	if (!preflight(&err)) {
		g_printerr("%s\n", err->message);
		return 2;
	}
	/* Check the window before starting sound, otherwise a window failure would leave the chain running. */
	if (!gtk_init_check()) {
		g_printerr("Could not open the window: no graphical session (WAYLAND_DISPLAY or DISPLAY).\n");
		return 1;
	}
	if (!chain_start(&st, &eq_id, &verb_id, &err)) {
		g_printerr("%s\n", err->message);
		return 1;
	}
	run_gui(eq_id, verb_id, &st);
	return 0;
}
