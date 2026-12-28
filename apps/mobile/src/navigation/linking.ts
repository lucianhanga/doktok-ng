export const TAB_BACK_BEHAVIOR = "history" as const;

export const linking = {
  prefixes: ["doktok://"],
  config: {
    screens: {
      Documents: {
        path: "documents",
        screens: {
          DocumentsList: "list",
          DocumentDetail: "detail/:id",
          PdfViewer: "pdf/:id",
        },
      },
      Scan: "scan",
      Chat: {
        path: "chat",
        screens: {
          ThreadsList: "threads",
          ChatThread: {
            path: "thread/:threadId",
            parse: {
              threadId: (value: string) => (value === "new" ? null : value),
            },
          },
        },
      },
      Insights: "insights",
      Activity: "activity",
    },
  },
};
