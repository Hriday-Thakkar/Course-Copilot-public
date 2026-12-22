// Real responses of the Repo Progress agent, captured from the compose stack with
// the mock LLM scripted, over a throwaway repository (a made-up author and history).
// They are typed on purpose: this file is under src/, so `tsc --noEmit` (CI) fails
// when the API types stop matching what the backend really returns. Nothing imports
// it except the logic tests, so Vite does not bundle it.
//
// Scenarios: never_run; mid_drop (5 items emitted, the second dropped by the judge,
// one downgraded, one not repository work); failed_latest and stuck_running (a newer
// run that failed / is still running, over the good run of mid_drop); not_refreshed
// (the clone could not be refreshed); activity_dropped (the only item, a "Repository
// activity" report, was dropped); empty (no repository is tagged project-code).

import type { AgentListing, AgentOutput, ToolCall } from "./api";

const neverRunListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": null,
  "stale": true
};

const neverRunOutput: AgentOutput = {
  "run": null,
  "items": []
};

const midDropListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 29,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not show this work.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 1
    },
    "error": null,
    "created_at": "2026-11-09T21:09:45",
    "finished_at": "2026-11-09T21:09:49"
  },
  "stale": false
};

const midDropOutput: AgentOutput = {
  "run": {
    "id": 29,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not show this work.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 1
    },
    "error": null,
    "created_at": "2026-11-09T21:09:45",
    "finished_at": "2026-11-09T21:09:49"
  },
  "items": [
    {
      "id": 56,
      "archetype": "status_item",
      "position": 0,
      "payload": {
        "label": "Search milestone — 2026-11-12",
        "state": "on_track",
        "detail": "The breadth-first search is implemented.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-12",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 4
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [
                {
                  "path": "src/search.py",
                  "text": "frontier = deque([start])"
                }
              ],
              "window": [
                "2026-10-01",
                "2026-11-09"
              ],
              "commits": [
                {
                  "line": "ef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier",
                  "changed": [
                    "src/search.py"
                  ]
                },
                {
                  "via": "history of src/search.py",
                  "line": "d65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
                  "changed": [
                    "README.md",
                    "src/search.py"
                  ]
                }
              ],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": 3,
              "refreshed": true,
              "tool_steps": [
                1,
                2
              ]
            },
            "resource_item_id": 15
          },
          {
            "excerpt": "Search milestone due 2026-11-12.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 58,
      "archetype": "status_item",
      "position": 2,
      "payload": {
        "label": "Report milestone — 2026-11-30",
        "state": "upcoming",
        "detail": "Nothing is expected yet.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-30",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 4
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-10-19",
                "2026-11-09"
              ],
              "commits": [],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": 21,
              "refreshed": true,
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          },
          {
            "excerpt": "Report milestone due 2026-11-30.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 59,
      "archetype": "status_item",
      "position": 3,
      "payload": {
        "label": "Warm-up exercise — 2026-11-03",
        "state": "on_track",
        "detail": "The grid parser was added. Judged up to the due date; whether it was submitted cannot be checked here.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-03",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 3
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-09-22",
                "2026-11-03"
              ],
              "commits": [
                {
                  "line": "7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser",
                  "changed": [
                    "src/grid.py"
                  ]
                }
              ],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": -6,
              "refreshed": true,
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          },
          {
            "excerpt": "Warm-up exercise was due 2026-11-03.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 60,
      "archetype": "status_item",
      "position": 4,
      "payload": {
        "label": "Reading quiz — 2026-11-01",
        "state": "unavailable",
        "detail": "The repository does not show enough to judge this assignment: the due date has passed.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-01",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 2
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-09-20",
                "2026-11-01"
              ],
              "commits": [],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": -8,
              "refreshed": true,
              "downgraded": {
                "reason": "the due date has passed",
                "proposed": "upcoming"
              },
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    }
  ]
};

const midDropTrace: ToolCall[] = [
  {
    "id": 19,
    "step": 1,
    "name": "git_log",
    "args": {
      "n": 20
    },
    "status": "ok",
    "result_preview": "commits:\n088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction\nef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier\n7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser\nd65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
    "created_at": "2026-11-09T21:09:48"
  },
  {
    "id": 20,
    "step": 2,
    "name": "read_file",
    "args": {
      "path": "src/search.py"
    },
    "status": "ok",
    "result_preview": "path:\nsrc/search.py\ncontent:\nfrom collections import deque\n\n\ndef search(grid, start, goal):\n    frontier = deque([start])\n    seen = {start}\n    while frontier:\n        cell = frontier.popleft()\n        if cell == goal:\n            return cell\n",
    "created_at": "2026-11-09T21:09:48"
  }
];

const failedLatestListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 30,
    "agent_id": "repo_progress_agent",
    "status": "failed",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not show this work.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 1
    },
    "error": "worker crashed while verifying",
    "created_at": "2026-11-09T21:09:50",
    "finished_at": "2026-11-09T21:09:54"
  },
  "stale": false
};

const failedLatestTrace: ToolCall[] = [
  {
    "id": 21,
    "step": 1,
    "name": "git_log",
    "args": {
      "n": 20
    },
    "status": "ok",
    "result_preview": "commits:\n088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction\nef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier\n7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser\nd65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
    "created_at": "2026-11-09T21:09:53"
  },
  {
    "id": 22,
    "step": 2,
    "name": "read_file",
    "args": {
      "path": "src/search.py"
    },
    "status": "ok",
    "result_preview": "path:\nsrc/search.py\ncontent:\nfrom collections import deque\n\n\ndef search(grid, start, goal):\n    frontier = deque([start])\n    seen = {start}\n    while frontier:\n        cell = frontier.popleft()\n        if cell == goal:\n            return cell\n",
    "created_at": "2026-11-09T21:09:53"
  }
];

const stuckRunningListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 31,
    "agent_id": "repo_progress_agent",
    "status": "running",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not show this work.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 1
    },
    "error": null,
    "created_at": "2026-11-09T20:29:56",
    "finished_at": null
  },
  "stale": false
};

const stuckRunningTrace: ToolCall[] = [
  {
    "id": 23,
    "step": 1,
    "name": "git_log",
    "args": {
      "n": 20
    },
    "status": "ok",
    "result_preview": "commits:\n088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction\nef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier\n7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser\nd65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
    "created_at": "2026-11-09T21:09:58"
  },
  {
    "id": 24,
    "step": 2,
    "name": "read_file",
    "args": {
      "path": "src/search.py"
    },
    "status": "ok",
    "result_preview": "path:\nsrc/search.py\ncontent:\nfrom collections import deque\n\n\ndef search(grid, start, goal):\n    frontier = deque([start])\n    seen = {start}\n    while frontier:\n        cell = frontier.popleft()\n        if cell == goal:\n            return cell\n",
    "created_at": "2026-11-09T21:09:58"
  }
];

const notRefreshedListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 32,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "Repository 1 could not be refreshed; showing the clone from the last successful fetch.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": false
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 0
    },
    "error": null,
    "created_at": "2026-11-09T21:10:00",
    "finished_at": "2026-11-09T21:10:04"
  },
  "stale": false
};

const notRefreshedOutput: AgentOutput = {
  "run": {
    "id": 32,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "Repository 1 could not be refreshed; showing the clone from the last successful fetch.",
        "Reading quiz — 2026-11-01: upcoming could not be supported (the due date has passed); shown as unavailable."
      ],
      "items_total": 5,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 2,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": false
          }
        ],
        "reported": [
          {
            "label": "Search milestone — 2026-11-12",
            "state": "on_track"
          },
          {
            "label": "Planner milestone — 2026-11-14",
            "state": "on_track"
          },
          {
            "label": "Report milestone — 2026-11-30",
            "state": "upcoming"
          },
          {
            "label": "Warm-up exercise — 2026-11-03",
            "state": "on_track"
          },
          {
            "label": "Reading quiz — 2026-11-01",
            "state": "unavailable"
          }
        ],
        "dangling_refs": 0,
        "dropped_cites": 0,
        "not_repo_work": [
          "Course survey — 2026-11-10"
        ],
        "unreadable_dates": 0,
        "ignored_duplicates": 0
      },
      "items_dropped": 0
    },
    "error": null,
    "created_at": "2026-11-09T21:10:00",
    "finished_at": "2026-11-09T21:10:04"
  },
  "items": [
    {
      "id": 71,
      "archetype": "status_item",
      "position": 0,
      "payload": {
        "label": "Search milestone — 2026-11-12",
        "state": "on_track",
        "detail": "The breadth-first search is implemented.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-12",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 4
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [
                {
                  "path": "src/search.py",
                  "text": "frontier = deque([start])"
                }
              ],
              "window": [
                "2026-10-01",
                "2026-11-09"
              ],
              "commits": [
                {
                  "line": "ef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier",
                  "changed": [
                    "src/search.py"
                  ]
                },
                {
                  "via": "history of src/search.py",
                  "line": "d65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
                  "changed": [
                    "README.md",
                    "src/search.py"
                  ]
                }
              ],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": 3,
              "refreshed": false,
              "tool_steps": [
                1,
                2
              ]
            },
            "resource_item_id": 15
          },
          {
            "excerpt": "Search milestone due 2026-11-12.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 72,
      "archetype": "status_item",
      "position": 1,
      "payload": {
        "label": "Planner milestone — 2026-11-14",
        "state": "on_track",
        "detail": "Path reconstruction exists.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-14",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 4
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-10-03",
                "2026-11-09"
              ],
              "commits": [
                {
                  "line": "088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction",
                  "changed": [
                    "src/planner.py"
                  ]
                }
              ],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": 5,
              "refreshed": false,
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          },
          {
            "excerpt": "Planner milestone due 2026-11-14.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 73,
      "archetype": "status_item",
      "position": 2,
      "payload": {
        "label": "Report milestone — 2026-11-30",
        "state": "upcoming",
        "detail": "Nothing is expected yet.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-30",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 4
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-10-19",
                "2026-11-09"
              ],
              "commits": [],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": 21,
              "refreshed": false,
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          },
          {
            "excerpt": "Report milestone due 2026-11-30.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 74,
      "archetype": "status_item",
      "position": 3,
      "payload": {
        "label": "Warm-up exercise — 2026-11-03",
        "state": "on_track",
        "detail": "The grid parser was added. Judged up to the due date; whether it was submitted cannot be checked here.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-03",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 3
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-09-22",
                "2026-11-03"
              ],
              "commits": [
                {
                  "line": "7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser",
                  "changed": [
                    "src/grid.py"
                  ]
                }
              ],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": -6,
              "refreshed": false,
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          },
          {
            "excerpt": "Warm-up exercise was due 2026-11-03.",
            "resource_item_id": 11
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    },
    {
      "id": 75,
      "archetype": "status_item",
      "position": 4,
      "payload": {
        "label": "Reading quiz — 2026-11-01",
        "state": "unavailable",
        "detail": "The repository does not show enough to judge this assignment: the due date has passed.",
        "source_refs": [
          {
            "evidence": {
              "due": "2026-11-01",
              "log": {
                "newest": "2026-11-05",
                "oldest": "2026-10-25",
                "returned": 4,
                "commit_count": 4,
                "covers_window": true,
                "commits_in_window": 2
              },
              "ref": "HEAD (default branch only)",
              "repo": 1,
              "as_of": "2026-11-09",
              "quotes": [],
              "window": [
                "2026-09-20",
                "2026-11-01"
              ],
              "commits": [],
              "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
              "days_left": -8,
              "refreshed": false,
              "downgraded": {
                "reason": "the due date has passed",
                "proposed": "upcoming"
              },
              "tool_steps": [
                1
              ]
            },
            "resource_item_id": 13
          }
        ]
      },
      "verification_status": "verified",
      "verifier_note": null
    }
  ]
};

const notRefreshedTrace: ToolCall[] = [
  {
    "id": 25,
    "step": 1,
    "name": "git_log",
    "args": {
      "n": 20
    },
    "status": "ok",
    "result_preview": "commits:\n088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction\nef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier\n7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser\nd65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
    "created_at": "2026-11-09T21:10:03"
  },
  {
    "id": 26,
    "step": 2,
    "name": "read_file",
    "args": {
      "path": "src/search.py"
    },
    "status": "ok",
    "result_preview": "path:\nsrc/search.py\ncontent:\nfrom collections import deque\n\n\ndef search(grid, start, goal):\n    frontier = deque([start])\n    seen = {start}\n    while frontier:\n        cell = frontier.popleft()\n        if cell == goal:\n            return cell\n",
    "created_at": "2026-11-09T21:10:03"
  }
];

const activityDroppedListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 34,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not support the count.",
        "No dated deadlines were available, so only recent activity is reported."
      ],
      "items_total": 1,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 1,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ]
      },
      "items_dropped": 1
    },
    "error": null,
    "created_at": "2026-11-09T21:10:07",
    "finished_at": "2026-11-09T21:10:10"
  },
  "stale": false
};

const activityDroppedOutput: AgentOutput = {
  "run": {
    "id": 34,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "The evidence does not support the count.",
        "No dated deadlines were available, so only recent activity is reported."
      ],
      "items_total": 1,
      "agent_details": {
        "repos": [
          {
            "repo": 1,
            "calls": 1,
            "title": "Throwaway project",
            "stopped": "answered",
            "head_sha": "088d6d7f0e89a94681e723e52c41bf0e566e9dd7",
            "refreshed": true
          }
        ]
      },
      "items_dropped": 1
    },
    "error": null,
    "created_at": "2026-11-09T21:10:07",
    "finished_at": "2026-11-09T21:10:10"
  },
  "items": []
};

const activityDroppedTrace: ToolCall[] = [
  {
    "id": 27,
    "step": 1,
    "name": "git_log",
    "args": {
      "n": 20
    },
    "status": "ok",
    "result_preview": "commits:\n088d6d7 2026-11-05T12:00:00Z Sam Student: Planner: path reconstruction\nef8e5e2 2026-11-02T12:00:00Z Sam Student: Search: breadth-first frontier\n7e37869 2026-11-01T12:00:00Z Sam Student: Warm-up: grid parser\nd65d44d 2026-10-25T12:00:00Z Sam Student: Initial skeleton",
    "created_at": "2026-11-09T21:10:09"
  }
];

const emptyListing: AgentListing = {
  "manifest": {
    "agent_id": "repo_progress_agent",
    "display_name": "Assignment Progress",
    "description": "Inspects the project repository through read-only tools and reports a status for each assignment, with evidence.",
    "required_resource_tags": [
      "project-code"
    ],
    "optional_upstream_agents": [
      "deadline_agent"
    ],
    "output_archetype": "status_item",
    "trigger": "on_demand",
    "cacheable": false,
    "dashboard_widget": false,
    "tools": [
      "list_files",
      "read_file",
      "git_log"
    ]
  },
  "latest_run": {
    "id": 36,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "No git repository has files tagged project-code, so there is nothing to inspect. Tag the repository's code files project-code."
      ],
      "items_total": 0,
      "items_dropped": 0
    },
    "error": null,
    "created_at": "2026-11-09T21:10:13",
    "finished_at": "2026-11-09T21:10:15"
  },
  "stale": false
};

const emptyOutput: AgentOutput = {
  "run": {
    "id": 36,
    "agent_id": "repo_progress_agent",
    "status": "succeeded",
    "trigger": "manual",
    "from_cache": false,
    "reused_run_id": null,
    "verification_summary": {
      "notes": [
        "No git repository has files tagged project-code, so there is nothing to inspect. Tag the repository's code files project-code."
      ],
      "items_total": 0,
      "items_dropped": 0
    },
    "error": null,
    "created_at": "2026-11-09T21:10:13",
    "finished_at": "2026-11-09T21:10:15"
  },
  "items": []
};

const emptyTrace: ToolCall[] = [];

export interface Scenario {
  listing: AgentListing;
  output: AgentOutput;
  toolcalls?: ToolCall[];
}

export const FIXTURES = {
  never_run: { listing: neverRunListing, output: neverRunOutput },
  mid_drop: { listing: midDropListing, output: midDropOutput, toolcalls: midDropTrace },
  failed_latest: { listing: failedLatestListing, output: midDropOutput, toolcalls: failedLatestTrace },
  stuck_running: { listing: stuckRunningListing, output: midDropOutput, toolcalls: stuckRunningTrace },
  not_refreshed: { listing: notRefreshedListing, output: notRefreshedOutput, toolcalls: notRefreshedTrace },
  activity_dropped: { listing: activityDroppedListing, output: activityDroppedOutput, toolcalls: activityDroppedTrace },
  empty: { listing: emptyListing, output: emptyOutput, toolcalls: emptyTrace },
} satisfies Record<string, Scenario>;
