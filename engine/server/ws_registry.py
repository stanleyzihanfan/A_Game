import traceback
from .game_state import GameState
from .logging_utils import warn, error

# -- Central op handler registry ------------------------------------------------
# Replaces the wsDispatch dict in the original backend.py. Mods call
# register_handler() to add their own ops.
#
# Namespacing:
# The registry tracks an "active namespace" (set by the mod loader while a
# mod's register() runs). Any unqualified op or handler name (no ":") is
# automatically prefixed with it: "syncBlocks" -> "testmod:syncBlocks".
# Strings that already contain ":" (e.g. every "core:something") pass
# through untouched, so core hooks stay hard-coded. While no mod is loading
# (namespace None), unqualified strings are an error.
class Registry:
    def __init__(self):
        # ops -> {handlerName: {"func": callable, "namespace": str|None}}
        self._handlers = {"core:tick": {}}
        # Stack of active namespaces; top frames the mod currently loading.
        self._namespace_stack = []

    # -- Namespace management ---------------------------------------------------
    def push_namespace(self, namespace):
        """Enter a mod's namespace. Call before loading a mod, pop after."""
        self._namespace_stack.append(namespace)

    def pop_namespace(self):
        """Leave the most recently pushed namespace."""
        if self._namespace_stack:
            self._namespace_stack.pop()

    def current_namespace(self):
        """Return the active namespace, or None if not inside mod loading."""
        return self._namespace_stack[-1] if self._namespace_stack else None

    # -- Name resolution ----------------------------------------------------------
    # Internal helper that turns a mod's unqualified op/handler name into a
    # fully-namespaced one at registration/retrieval time.
    def _resolve(self, name):
        """Prefix an unqualified name with the active namespace.

        Strings that already contain ":" (e.g. "core:tick") are returned
        unchanged. Qualified strings with a foreign namespace are also kept
        as-is — cross-namespace references are allowed.

        :param name: Op or handler name to resolve
        :return: Fully-qualified name
        :raises RuntimeError: If name is unqualified and no namespace is active
        """
        if name is None:
            return name
        if ":" in name:
            return name
        namespace = self.current_namespace()
        if namespace is None:
            raise RuntimeError(
                f"Cannot use unqualified name '{name}' outside of mod loading — "
                f"ops and handler names must be namespaced (e.g. 'mymod:{name}')"
            )
        return f"{namespace}:{name}"

    # -- Handler registration ------------------------------------------------------
    # The main API mods use at load time to declare their handlers. Registers
    # under an op, capturing the namespace active at registration so dispatch()
    # can re-enter it later.
    def register_handler(self, op: str, func=None, name:str = None):
        """
        Register a handler.

        Unqualified op/handler names are automatically prefixed with the
        namespace of the mod being loaded. The handler remembers the namespace
        active at registration, so dispatch() re-enters it while the handler
        runs — the handler's own unqualified names/keys keep resolving to its
        mod's namespace even when dispatched long after loading.

        :param op: Name of event hook
        :param func: Function object of handler
        :param name: Name of handler function
        """
        handlerName=name
        # Capture the namespace active at registration (None for core code)
        handlerNamespace = self.current_namespace()
        op = self._resolve(op)
        if name is not None:
            name = self._resolve(name)
            handlerName=name
        # Create new event hook if not created
        if not op in self._handlers:
            self._handlers[op]={}
            print(f"  Event Hook {op} created.")
        # Exit early if no function is provided (only registers event hook)
        if func is None:
            return
        # If name is not provided, use a unique id to prevent collision
        if handlerName==None:
            handlerName=f"_lambda_{id(func)}"
        # Warn if another handler with same name already exists
        if handlerName in self._handlers[op]:
            warn("Handler {} already registered under {}, overwriting!", handlerName, op)
        # Register function in _handlers
        self._handlers[op][handlerName]={"func":func,"namespace":handlerNamespace}
        print(f"    New handler {handlerName} registered under {op}.")

    def unregister_handler(self, op: str, name: str = None) -> bool:
        """
        Remove a handler registered under an op.

        The mirror of register_handler(): same (op, name) pair, one removes what
        the other installs. This is how an addon mod disables a handler owned by
        another mod — register_handler() can only REPLACE one, and replacing is
        not the same as removing (you would have to supply a substitute with a
        compatible signature).

        Names are the contract. Because a handler's fully-qualified name is
        stable and visible (get_handler(op) returns the whole op's dict, so the
        registered names can be read at runtime), an addon does not need
        namespace filtering to find its target: it names it directly, e.g.
        unregister_handler("core:tick", "player_position:movement_handler").

        The op and name are resolved through the active namespace exactly as
        register_handler() resolves them, so pass them in the same form you
        registered them under ("core:tick" passes through untouched).

        Returns bool rather than raising, because the realistic failure is
        "you targeted the wrong name" and a silent no-op would hide exactly the
        bug that name-based targeting makes likely. Check the return value.

        :param op: Event hook to remove from
        :param name: Name of handler to remove
        :return: True if a handler was removed, False if the op or name was not
        registered.
        """
        op = self._resolve(op)
        if name is None:
            return False
        name = self._resolve(name)
        handlers = self._handlers.get(op)
        if not handlers or name not in handlers:
            return False
        del handlers[name]
        print(f"    Handler {name} removed from {op}.")
        return True

    # -- Handler retrieval ----------------------------------------------------------
    # Looks up a handler record (or a whole op's dict) by name, shared by
    # get_handler and dispatch.
    def get_handler(self, op:str, name:str = None):
        """
        Get a handler.

        :param op: Event hook to look under
        :param name: Optional, name of handler to get
        :return: If name is provided, returns the handler record
        {"func", "namespace"} (use ["func"] for the callable).
        If name is not provided/None, returns full event hook of
        handler+name as a dictionary. Returns None if not found.
        """
        op = self._resolve(op)
        if name is not None:
            name = self._resolve(name)
        # Return handler if name is provided
        if name and op in self._handlers:
            return self._handlers[op].get(name)
        # Return full dict under event hook (name not provided)
        return self._handlers.get(op)

    # -- Dispatch -------------------------------------------------------------------
    # Runs every handler registered under an op, each inside the namespace it was
    # registered under, passing the game state and registry to the handler.
    #
    # IMPORTANT — the list(...) snapshot is load-bearing. handlers.items() returns
    # a LIVE view over the underlying dict, so a handler that calls
    # unregister_handler() (on itself or another handler) while this loop is
    # running would raise "RuntimeError: dictionary changed size during
    # iteration". list(handlers.items()) copies the pairs up front, so the loop
    # walks the set of handlers as it stood when dispatch began. Do NOT drop the
    # list() wrapper.
    def dispatch(self, op: str, gameState:GameState):
        """
        Dispatch a hook/handler.

        Dispatch intentionally does NOT auto-namespace the op itself: op is
        used as given. But each handler is invoked inside the namespace it
        was registered under (None for core code), so its own unqualified
        names/keys resolve to its mod's namespace at runtime.

        :param op: Event hook to dispatch
        """
        handlers=self.get_handler(op)
        if handlers:
            for handlerName,record in list(handlers.items()):
                func=record["func"]
                namespace=record["namespace"]
                if namespace is not None:
                    self.push_namespace(namespace)
                    if gameState is not None and hasattr(gameState,"push_namespace"):
                        gameState.push_namespace(namespace)
                try:
                    func(gameState,self)
                except Exception as e:
                    error("Handler '{}' under '{}' failed:", handlerName, op)
                    traceback.print_exc()
                    e.add_note("Handled")
                    raise
                finally:
                    if namespace is not None:
                        self.pop_namespace()
                        if gameState is not None and hasattr(gameState,"pop_namespace"):
                            gameState.pop_namespace()