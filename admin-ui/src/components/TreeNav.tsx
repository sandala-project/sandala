import { useEffect, useRef, useState, type DragEvent, type MouseEvent } from "react";
import { Icon, type IconName } from "./Icon";

type TreeNavAction = {
  ariaLabel: string;
  icon: IconName;
  onClick: (event: MouseEvent<HTMLButtonElement>) => void;
  title: string;
};

export type TreeNavItem = {
  actionAriaLabel?: string;
  actionIcon?: "plus";
  actionTitle?: string;
  actions?: TreeNavAction[];
  onActionClick?: (event: MouseEvent<HTMLButtonElement>) => void;
  children?: TreeNavItem[];
  hasChildren?: boolean;
  id: string;
  isActive?: boolean;
  isExpanded?: boolean;
  isLoading?: boolean;
  canReorder?: boolean;
  reorderGroup?: string;
  onClick?: () => void;
  onToggle?: () => void;
  title: string;
};

type DropPosition = "before" | "after";
type ReorderOptions = {
  disabled: boolean;
  label: string;
  onReorder: (sourceId: string, targetId: string, position: DropPosition) => void;
};
type DropTarget = { id: string; position: DropPosition };

export function TreeNav({ items, reorder }: { items: TreeNavItem[]; reorder?: ReorderOptions }) {
  const [draggedItem, setDraggedItem] = useState<TreeNavItem | null>(null);
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null);
  const dragRef = useRef<TreeNavItem | null>(null);

  function endDrag() {
    dragRef.current = null;
    setDraggedItem(null);
    setDropTarget(null);
  }

  useEffect(() => {
    if (reorder?.disabled) {
      endDrag();
    }
  }, [reorder?.disabled]);

  function dropOn(item: TreeNavItem, position: DropPosition) {
    const source = dragRef.current;
    endDrag();
    if (source && !reorder?.disabled && source.id !== item.id && source.reorderGroup === item.reorderGroup) {
      reorder?.onReorder(source.id, item.id, position);
    }
  }

  function updateDropTarget(target: DropTarget | null) {
    setDropTarget((current) => current?.id === target?.id && current?.position === target?.position ? current : target);
  }

  const drag = reorder ? {
    ...reorder,
    draggedItem,
    dropTarget,
    endDrag,
    dropOn,
    startDrag: (item: TreeNavItem) => {
      dragRef.current = item;
      setDraggedItem(item);
      setDropTarget(null);
    },
    setDropTarget: updateDropTarget,
  } : undefined;

  return (
    <div aria-busy={reorder?.disabled} className="tree-nav" role="tree">
      {items.map((item) => (
        <TreeNavNode drag={drag} item={item} key={item.id} />
      ))}
    </div>
  );
}

type TreeDragState = ReorderOptions & {
  draggedItem: TreeNavItem | null;
  dropTarget: DropTarget | null;
  endDrag: () => void;
  dropOn: (item: TreeNavItem, position: DropPosition) => void;
  startDrag: (item: TreeNavItem) => void;
  setDropTarget: (target: DropTarget | null) => void;
};

function TreeNavNode({ drag, item }: { drag?: TreeDragState; item: TreeNavItem }) {
  const rowRef = useRef<HTMLDivElement>(null);
  const hasChildren = item.hasChildren === true;
  const canToggle = hasChildren && item.onToggle !== undefined;
  const canDrag = item.canReorder === true && drag !== undefined;
  const canDrop = drag !== undefined && !drag.disabled && drag.draggedItem !== null
    && item.reorderGroup !== undefined && drag.draggedItem.reorderGroup === item.reorderGroup
    && drag.draggedItem.id !== item.id;
  const dropPosition = drag?.dropTarget?.id === item.id ? drag.dropTarget.position : null;

  function getDropPosition(event: DragEvent<HTMLDivElement>): DropPosition {
    const bounds = rowRef.current!.getBoundingClientRect();
    return event.clientY < bounds.top + bounds.height / 2 ? "before" : "after";
  }
  const actions = item.actions ?? (item.onActionClick ? [{
    ariaLabel: item.actionAriaLabel ?? item.actionTitle ?? "",
    icon: item.actionIcon ?? "plus",
    onClick: item.onActionClick,
    title: item.actionTitle ?? "",
  }] : []);

  return (
    <div
      className={[
        "tree-nav-node",
        drag?.draggedItem?.id === item.id ? "is-dragging" : "",
        dropPosition ? `is-drop-${dropPosition}` : "",
      ].filter(Boolean).join(" ")}
      onDragLeave={(event) => {
        if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) && drag?.dropTarget?.id === item.id) {
          drag.setDropTarget(null);
        }
      }}
      onDragOver={(event) => {
        if (!drag?.draggedItem) return;
        event.stopPropagation();
        event.dataTransfer.dropEffect = canDrop ? "move" : "none";
        if (canDrop) {
          event.preventDefault();
          drag.setDropTarget({ id: item.id, position: getDropPosition(event) });
        } else {
          drag.setDropTarget(null);
        }
      }}
      onDrop={(event) => {
        if (!drag?.draggedItem) return;
        event.preventDefault();
        event.stopPropagation();
        if (canDrop) drag.dropOn(item, getDropPosition(event));
        else drag.endDrag();
      }}
    >
      <div
        aria-expanded={hasChildren ? item.isExpanded : undefined}
        className={`tree-nav-item ${item.isActive ? "is-active" : ""}`}
        role="treeitem"
        ref={rowRef}
        style={{ paddingLeft: "8px" }}
      >
        {canToggle ? (
          <button
            aria-expanded={item.isExpanded}
            className="tree-nav-toggle"
            onMouseDown={preventMouseFocus}
            onClick={item.onToggle}
            type="button"
          >
            <TreeChevron expanded={item.isExpanded === true} visible />
          </button>
        ) : (
          <span className="tree-nav-toggle tree-nav-toggle-static" aria-hidden="true">
            <TreeChevron expanded={item.isExpanded === true} visible={hasChildren} />
          </span>
        )}

        <button
          className="tree-nav-select"
          onMouseDown={preventMouseFocus}
          onClick={item.onClick}
          type="button"
        >
          <div className="tree-nav-title-row">
            <span className="tree-nav-title">{item.title}</span>
            {item.isLoading ? <span className="tree-nav-loading-dot" aria-hidden="true" /> : null}
          </div>
        </button>
      </div>

      {actions.length > 0 || canDrag ? <div className="tree-nav-actions">
        {canDrag ? (
          <button
            aria-label={drag.label}
            className={`tree-nav-action tree-nav-reorder-handle ${item.isActive ? "is-visible" : ""}`}
            disabled={drag.disabled}
            draggable={!drag.disabled}
            onClick={(event) => event.stopPropagation()}
            onDragEnd={drag.endDrag}
            onDragStart={(event) => {
              event.stopPropagation();
              event.dataTransfer.effectAllowed = "move";
              event.dataTransfer.setData("text/plain", item.id);
              drag.startDrag(item);
            }}
            title={drag.label}
            type="button"
          >
            <Icon name="field-reorder" size="tiny" />
          </button>
        ) : null}
        {actions.map((action) => (
          <button
            aria-label={action.ariaLabel}
            className="tree-nav-action"
            key={action.ariaLabel}
            onMouseDown={preventMouseFocus}
            onClick={(event) => {
              event.stopPropagation();
              action.onClick(event);
            }}
            title={action.title}
            type="button"
          >
            <Icon name={action.icon} size="tiny" />
          </button>
        ))}
      </div> : null}

      {item.isExpanded && (item.children?.length ?? 0) > 0 ? (
        <div className="tree-nav-children" role="group">
          {item.children?.map((child) => (
            <TreeNavNode drag={drag} item={child} key={child.id} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function preventMouseFocus(event: MouseEvent<HTMLButtonElement>) {
  event.preventDefault();
}

function TreeChevron({ expanded, visible }: { expanded?: boolean; visible: boolean }) {
  return (
    <span className={`tree-nav-chevron ${visible ? "" : "is-hidden"}`.trim()} aria-hidden="true">
      <Icon className={`tree-nav-chevron-icon ${expanded ? "is-expanded" : ""}`} name="chevron-right" size="tiny" weight="strong" />
    </span>
  );
}
