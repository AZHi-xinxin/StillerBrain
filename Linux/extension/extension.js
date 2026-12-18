import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const API = `<node>
<interface name="org.orbis.StarSea.Wallpaper">
  <method name="ListVisible"><arg name="pids" type="au" direction="out"/></method>
</interface>
</node>`;

function matches(win) {
    return win?.get_window_type() === Meta.WindowType.DESKTOP &&
        win.get_wm_class() === 'OrbisStarSeaWall' &&
        win.get_title() === 'Orbis StarSea Wallpaper';
}

export default class StarSeaWallpaper extends Extension {
    enable() {
        this._windows = new Map();
        this._beforePaint = 0;
        this._mapSignal = global.window_manager.connect_after('map',
            (_wm, actor) => this._adopt(actor));
        for (const actor of global.get_window_actors())
            this._adopt(actor);
        this._service = Gio.DBusExportedObject.wrapJSObject(API, this);
        this._service.export(Gio.DBus.session, '/org/orbis/StarSea/Wallpaper');
    }

    _adopt(actor) {
        const win = actor.meta_window;
        if (this._windows.has(actor) || !matches(win))
            return;
        actor.opacity = 0;
        this._windows.set(actor, actor.connect('destroy', () => this._release(actor)));
        if (!this._beforePaint)
            this._beforePaint = global.stage.connect('before-paint', () => this._arrange());
        this._arrange();
    }

    _arrange() {
        const bg = Main.layoutManager._backgroundGroup;
        const group = global.window_group;
        let previous = bg;
        for (const actor of this._windows.keys()) {
            if (!bg || bg.get_parent() !== group || actor.get_parent() !== group ||
                !matches(actor.meta_window)) {
                actor.opacity = 0;
                continue;
            }
            if (actor.get_previous_sibling() !== previous)
                group.set_child_above_sibling(actor, previous);
            // Under Xwayland the initial _NET_WM_WINDOW_OPACITY applies to
            // the child surface. Keep that property untouched for fallback.
            if (actor.get_previous_sibling() === previous) {
                const surface = actor.get_first_child();
                if (surface && surface.opacity !== 255)
                    surface.opacity = 255;
                if (actor.opacity !== 255)
                    actor.opacity = 255;
            } else {
                actor.opacity = 0;
            }
            previous = actor;
        }
    }

    _release(actor) {
        actor.disconnect(this._windows.get(actor));
        this._windows.delete(actor);
        if (!this._windows.size && this._beforePaint) {
            global.stage.disconnect(this._beforePaint);
            this._beforePaint = 0;
        }
    }

    ListVisible() {
        return [...this._windows.keys()]
            .filter(a => a.opacity === 255 && a.get_first_child()?.opacity === 255 && a.mapped && matches(a.meta_window))
            .map(a => a.meta_window.get_pid()).filter(p => p > 0);
    }

    disable() {
        global.window_manager.disconnect(this._mapSignal);
        this._service.unexport();
        this._service = null;
        for (const actor of this._windows.keys()) {
            actor.opacity = 0;
            const surface = actor.get_first_child();
            if (surface)
                surface.opacity = 0;
            this._release(actor);
        }
        this._windows = null;
    }
}
