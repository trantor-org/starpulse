// A Board whose States are renamed, and the roles its machine declares (the wire form of `renamed-board.yaml`): the page reads the roles, never a State's name.
import type { Roles } from "../../api";

export const RENAMED_NAMES: Record<string, string> = {
  inbox: "Inbox",
  todo: "To do",
  parked: "Parked",
  doing: "Doing",
  checking: "Checking",
  on_me: "On me",
  shipped: "Shipped",
  gone: "Gone",
};

export const RENAMED_ROLES: Roles = {
  initial: "inbox",
  final: "gone",
  done: "shipped",
  working: "doing",
  ready: "todo",
  waiting: "parked",
  review: "checking",
  attention: "on_me",
  startable: ["on_me", "parked", "todo"],
  lanes: ["todo", "parked", "doing", "checking", "on_me"],
};
