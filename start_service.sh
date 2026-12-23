#!/bin/bash

# Twitter数据爬取服务启动脚本
# 使用方法: ./start_service.sh [start|stop|restart|status] [interval]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 使后台服务及监控重启都能读取同一份本地密钥；.env 已被 Git 忽略。
if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    . "$SCRIPT_DIR/.env"
    set +a
fi

SERVICE_NAME="twitter-crawler"
PID_FILE="$SCRIPT_DIR/${SERVICE_NAME}.pid"
LOG_FILE="$SCRIPT_DIR/service.log"

# 默认配置
DEFAULT_INTERVAL=60
DEFAULT_MAX_PAGES=100
DEFAULT_PAGE_SIZE=100
DEFAULT_HOURS_LIMIT=1.5  # 每60分钟运行，保留30分钟重叠窗口

# 颜色输出
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# 检查服务状态
check_status() {
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p $PID > /dev/null 2>&1; then
            print_info "服务正在运行 (PID: $PID)"
            return 0
        else
            print_warning "PID文件存在但进程不存在，清理PID文件"
            rm -f "$PID_FILE"
            return 1
        fi
    else
        print_info "服务未运行"
        return 1
    fi
}

# 停止服务
stop_service() {
    print_info "正在停止推文数据爬取服务..."
    
    # 停止现有的所有爬虫进程
    pkill -f "python.*main.py.*schedule" 2>/dev/null
    
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p $PID > /dev/null 2>&1; then
            kill $PID
            sleep 3
            if ps -p $PID > /dev/null 2>&1; then
                print_warning "进程未响应，强制终止"
                kill -9 $PID
            fi
        fi
        rm -f "$PID_FILE"
    fi
    
    # 移除监控定时任务
    remove_monitoring
    
    print_success "服务已停止"
}

# 启动服务
start_service() {
    local interval=${1:-$DEFAULT_INTERVAL}
    local max_pages=${2:-$DEFAULT_MAX_PAGES}
    local page_size=${3:-$DEFAULT_PAGE_SIZE}
    local hours_limit=${4:-$DEFAULT_HOURS_LIMIT}
    
    # 检查服务是否已在运行
    if check_status > /dev/null 2>&1; then
        print_error "服务已在运行，请先停止服务"
        return 1
    fi
    
    print_info "启动推文数据爬取服务..."
    print_info "配置: 间隔=${interval}分钟, 页数=${max_pages}（最多100页）, 每页数量由 TwexAPI 决定"
    print_info "智能时间检测: 拉取过去${hours_limit}小时数据，支持UTC时间转换，自动优化停止时机"
    
    # 创建日志目录
    mkdir -p "$(dirname "$LOG_FILE")"
    
    # 启动服务（防止系统待机时停止）
    # 1. 使用caffeinate防止系统休眠影响进程
    # 2. 设置高优先级
    # 3. 禁用App Nap (macOS)
    
    if [[ "$OSTYPE" == "darwin"* ]]; then
        # macOS系统
        print_info "检测到macOS，使用防休眠启动..."
        caffeinate -i nohup "$SCRIPT_DIR/venv/bin/python" main.py --mode schedule \
            --interval $interval \
            --max-pages $max_pages \
            --page-size $page_size \
            --hours-limit $hours_limit > "$LOG_FILE" 2>&1 &
    else
        # Linux系统
        nohup nice -n -5 "$SCRIPT_DIR/venv/bin/python" main.py --mode schedule \
            --interval $interval \
            --max-pages $max_pages \
            --page-size $page_size \
            --hours-limit $hours_limit > "$LOG_FILE" 2>&1 &
    fi
    
    local pid=$!
    echo $pid > "$PID_FILE"
    
    # 等待服务启动
    sleep 3
    if ps -p $pid > /dev/null 2>&1; then
        print_success "服务启动成功 (PID: $pid)"
        print_info "日志文件: $LOG_FILE"
        print_info "PID文件: $PID_FILE"
        
        # 设置监控定时任务
        setup_monitoring
    else
        print_error "服务启动失败"
        rm -f "$PID_FILE"
        return 1
    fi
}

# 设置监控定时任务
setup_monitoring() {
    local monitor_script="$SCRIPT_DIR/service_monitor.sh"
    
    if [ ! -f "$monitor_script" ]; then
        print_warning "监控脚本不存在: $monitor_script"
        return 1
    fi
    
    # 检查是否已有监控任务
    local cron_entry="*/5 * * * * $monitor_script >/dev/null 2>&1"
    local existing_cron=$(crontab -l 2>/dev/null | grep -F "$monitor_script" | head -1)
    
    if [ -n "$existing_cron" ]; then
        print_info "监控定时任务已存在: $existing_cron"
        return 0
    fi
    
    # 添加监控定时任务
    print_info "设置监控定时任务 (每5分钟检查一次)..."
    
    # 获取当前crontab
    local temp_cron=$(mktemp)
    crontab -l 2>/dev/null > "$temp_cron"
    
    # 添加新的监控任务
    echo "# Twitter Crawler Service Monitor" >> "$temp_cron"
    echo "$cron_entry" >> "$temp_cron"
    
    # 安装新的crontab
    if crontab "$temp_cron" 2>/dev/null; then
        print_success "监控定时任务设置成功"
        print_info "监控频率: 每5分钟检查一次服务状态"
        print_info "监控日志: $SCRIPT_DIR/monitor.log"
    else
        print_error "设置监控定时任务失败"
        print_info "请手动添加以下cron任务:"
        print_info "$cron_entry"
    fi
    
    rm -f "$temp_cron"
}

# 移除监控定时任务
remove_monitoring() {
    local monitor_script="$SCRIPT_DIR/service_monitor.sh"
    
    # 获取当前crontab
    local temp_cron=$(mktemp)
    if crontab -l 2>/dev/null > "$temp_cron"; then
        # 移除包含监控脚本的行
        grep -vF "$monitor_script" "$temp_cron" > "$temp_cron.new"
        
        # 如果有变化，更新crontab
        if ! cmp -s "$temp_cron" "$temp_cron.new"; then
            if crontab "$temp_cron.new" 2>/dev/null; then
                print_info "监控定时任务已移除"
            else
                print_warning "移除监控定时任务失败"
            fi
        fi
        
        rm -f "$temp_cron.new"
    fi
    
    rm -f "$temp_cron"
}

# 重启服务
restart_service() {
    print_info "重启推文数据爬取服务..."
    stop_service
    sleep 2
    start_service "$@"
}

# 显示服务日志
show_logs() {
    local lines=${1:-50}
    if [ -f "$LOG_FILE" ]; then
        print_info "显示最新 $lines 行日志:"
        echo "----------------------------------------"
        tail -n $lines "$LOG_FILE"
    else
        print_warning "日志文件不存在"
    fi
}

# 执行单次爬取
run_once() {
    local max_pages=${1:-$DEFAULT_MAX_PAGES}
    local page_size=${2:-$DEFAULT_PAGE_SIZE}
    local hours_limit=${3:-$DEFAULT_HOURS_LIMIT}
    
    print_info "开始执行单次推文数据爬取..."
    print_info "配置: 页数=${max_pages}（最多100页）, 每页数量由 TwexAPI 决定"
    print_info "智能时间检测: 拉取过去${hours_limit}小时数据，支持UTC时间转换，自动优化停止时机"
    
    # 创建日志目录
    mkdir -p "$(dirname "$LOG_FILE")"
    
    # 执行单次爬取
    print_info "正在爬取数据，请稍候..."
    "$SCRIPT_DIR/venv/bin/python" main.py --mode once \
        --max-pages $max_pages \
        --page-size $page_size \
        --hours-limit $hours_limit 2>&1 | tee -a "$LOG_FILE"
    
    local exit_code=${PIPESTATUS[0]}
    
    if [ $exit_code -eq 0 ]; then
        print_success "单次爬取完成"
    else
        print_error "单次爬取失败 (退出码: $exit_code)"
        return 1
    fi
}

# 显示监控状态
show_monitor() {
    local monitor_script="$SCRIPT_DIR/service_monitor.sh"
    local monitor_log="$SCRIPT_DIR/monitor.log"
    
    print_info "=== 监控状态 ==="
    
    # 检查监控定时任务
    local existing_cron=$(crontab -l 2>/dev/null | grep -F "$monitor_script")
    if [ -n "$existing_cron" ]; then
        print_success "监控定时任务: 已启用"
        echo "  $existing_cron"
    else
        print_warning "监控定时任务: 未启用"
    fi
    
    # 显示监控日志
    if [ -f "$monitor_log" ]; then
        print_info "最近监控日志 (最新10行):"
        echo "----------------------------------------"
        tail -n 10 "$monitor_log"
    else
        print_info "监控日志: 无记录"
    fi
}

# 显示帮助信息
show_help() {
    echo "Twitter数据爬取服务管理脚本"
    echo ""
    echo "使用方法:"
    echo "  $0 [命令] [参数]"
    echo ""
    echo "命令:"
    echo "  start [间隔] [页数] [每页条数] [小时限制]  启动服务 (默认: 60分钟, 100页, 1.5小时；每页条数参数对 TwexAPI 无效)"
    echo "  stop                                   停止服务"
    echo "  restart [间隔] [页数] [每页条数] [小时限制] 重启服务"
    echo "  status                                 查看服务状态"
    echo "  once [页数] [每页条数] [小时限制]         执行单次爬取 (默认: 100页, 1.5小时)"
    echo "  logs [行数]                            查看日志 (默认50行)"
    echo "  monitor                                查看监控状态和日志"
    echo "  help                                   显示帮助"
    echo ""
    echo "示例:"
    echo "  $0 start                    # 使用默认配置启动"
    echo "  $0 start 10                 # 10分钟间隔启动"
    echo "  $0 start 60 50 100 24       # 60分钟间隔，50页，每页100条，24小时时间限制"
    echo "  $0 once                     # 执行单次爬取"
    echo "  $0 once 50 100 12           # 单次爬取50页，每页100条，12小时时间限制"
    echo "  $0 logs 100                 # 查看最新100行日志"
    echo "  $0 monitor                  # 查看监控状态"
    echo ""
    echo "智能时间检测功能:"
    echo "  • 跟踪每个项目/用户的独立时间线"
    echo "  • 只有当所有项目都超过时间限制时才停止拉取"
    echo "  • 避免因单个项目超时而导致其他项目数据丢失"
    echo "  • 自动UTC时间转换，确保时间窗口准确过滤"
    echo "  • 自动优化API请求次数，避免资源浪费"
    echo ""
    echo "防待机功能:"
    echo "  • macOS: 使用caffeinate防止系统休眠影响服务"
    echo "  • Linux: 使用nice设置高优先级"  
    echo "  • 自动设置每5分钟的监控检查，确保服务持续运行"
    echo ""
    echo "文件位置:"
    echo "  PID文件: $PID_FILE"
    echo "  日志文件: $LOG_FILE"
}

# 主程序
case "$1" in
    "start")
        start_service "$2" "$3" "$4" "$5"
        ;;
    "stop")
        stop_service
        ;;
    "restart")
        restart_service "$2" "$3" "$4" "$5"
        ;;
    "status")
        check_status
        if [ -f "$LOG_FILE" ]; then
            print_info "最新日志:"
            echo "----------------------------------------"
            tail -n 5 "$LOG_FILE"
        fi
        ;;
    "once")
        run_once "$2" "$3" "$4"
        ;;
    "logs")
        show_logs "$2"
        ;;
    "monitor")
        show_monitor
        ;;
    "help"|"-h"|"--help")
        show_help
        ;;
    *)
        print_error "未知命令: $1"
        echo ""
        show_help
        exit 1
        ;;
esac
