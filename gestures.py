class GestureMatcher:
    double_window = 0.30
    long_threshold = 0.65

    def __init__(self, double=False, long=False):
        self.double = double
        self.long = long
        self.reset()

    def reset(self):
        self.down_at = None
        self.single_deadline = None
        self.consumed = False

    def advance(self, when):
        if (self.long and self.down_at is not None and not self.consumed
                and when >= self.down_at + self.long_threshold):
            actions = ('long',) if self.single_deadline is None else ('single', 'long')
            self.single_deadline = None
            self.consumed = True
            return actions
        if self.down_at is None and self.single_deadline is not None and when >= self.single_deadline:
            self.single_deadline = None
            return ('single',)
        return ()

    def edge(self, pressed, when):
        actions = self.advance(when)
        if pressed:
            if self.down_at is None:
                self.down_at = when
                self.consumed = not (self.double or self.long)
                if self.consumed:
                    actions += ('single',)
            return actions

        if self.down_at is None:
            return actions
        was_long = when >= self.down_at + self.long_threshold
        self.down_at = None
        if self.consumed:
            return actions
        if not self.double or was_long:
            if self.single_deadline is not None:
                actions += ('single',)
            self.single_deadline = None
            return actions + ('single',)
        if self.single_deadline is not None:
            self.single_deadline = None
            return actions + ('double',)
        self.single_deadline = when + self.double_window
        return actions
