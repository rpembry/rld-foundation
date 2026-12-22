"""Add a fixed synthetic sequence to a disposable test viewer only."""
from pathlib import Path
import sys
p=Path('host/viewer').read_text()
p=p.replace('        GLib.timeout_add_seconds(5,self.check)', '''        GLib.timeout_add_seconds(5,self.check)
        assert os.environ['XDG_RUNTIME_DIR'].startswith('/tmp/rld-input-test.')
        self.sequence=[]
        for k in [30,48,46,46,45,21,44,2,3]:
            self.sequence.extend([(k,True),(k,False)])
        self.sequence.append((42,True))
        for k in [30,2]:
            self.sequence.extend([(k,True),(k,False)])
        self.sequence.append((42,False))
        self.sequence = self.sequence*6
        self.sequence.extend([(0,False)]*20)
        self.sequence.extend([(48,True),(48,False)])
        GLib.timeout_add(1900,self.play)
    def play(self):
        print('Test guest',self.opened,self.window.is_active(),self.display.get_property("ready"),self.display.get_property("keypress-delay"),flush=True)
        GLib.timeout_add(DELTA,self.step)
        return False
    def step(self):
        if not self.sequence: return False
        sc,pressed=self.sequence.pop(0)
        if not sc:return True
        key=Gdk.Event.new(Gdk.EventType.KEY_PRESS if pressed else Gdk.EventType.KEY_RELEASE)
        key.window=self.display.get_window()
        key.send_event=True
        key.set_device(self.display.get_display().get_default_seat().get_keyboard())
        key.hardware_keycode=sc+8
        key.keyval=Gdk.Keymap.get_for_display(self.display.get_display()).get_entries_for_keycode(sc+8)[2][0]
        key.time=Gtk.get_current_event_time()
        self.display.event(key)
        return True''')
Path(sys.argv[1]).write_text(p.replace('DELTA','1'))
