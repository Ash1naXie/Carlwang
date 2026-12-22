#!/usr/bin/env python3
"""
配置设置脚本
帮助用户快速设置项目配置文件
"""

import json
import os
import shutil
import shlex
from getpass import getpass
from pathlib import Path

def setup_config():
    """设置配置文件"""
    config_dir = Path("config")
    template_file = config_dir / "config.json.template"
    config_file = config_dir / "config.json"
    
    print("🚀 Twitter数据爬虫配置设置")
    print("=" * 50)
    
    # 检查模板文件是否存在
    if not template_file.exists():
        print("❌ 模板文件不存在：config/config.json.template")
        return False
    
    # 如果配置文件已存在，询问是否覆盖
    if config_file.exists():
        response = input("⚠️  配置文件已存在，是否覆盖？(y/N): ").strip().lower()
        if response != 'y':
            print("取消设置")
            return False
    
    # 读取模板文件
    with open(template_file, 'r', encoding='utf-8') as f:
        config = json.load(f)
    
    print("\n📝 请输入以下配置信息：")
    
    # TwexAPI 密钥单独写入被 Git 忽略的 .env，供 start_service.sh 读取。
    print("\n1️⃣ TwexAPI 配置:")
    api_key = getpass("请输入 TwexAPI Key（留空则保持现有设置）: ").strip()
    
    # OpenAI API配置
    print("\n2️⃣ OpenAI API配置:")
    openai_key = input("请输入OpenAI API Key (sk-...): ").strip()
    if openai_key:
        config['chatgpt']['api_key'] = openai_key
    
    # 数据库配置
    print("\n3️⃣ 数据库配置:")
    db_host = input("请输入数据库主机地址 (默认: 34.46.218.219): ").strip()
    if db_host:
        config['database']['host'] = db_host
    
    db_name = input("请输入数据库名称 (默认: public_data): ").strip()
    if db_name:
        config['database']['database'] = db_name
    
    db_user = input("请输入数据库用户名 (默认: transaction): ").strip()
    if db_user:
        config['database']['username'] = db_user
    
    db_password = input("请输入数据库密码: ").strip()
    if db_password:
        config['database']['password'] = db_password
    
    # 保存配置文件
    try:
        with open(config_file, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        if api_key:
            env_file = Path('.env')
            lines = env_file.read_text(encoding='utf-8').splitlines() if env_file.exists() else []
            lines = [line for line in lines if not line.startswith('TWEXAPI_KEY=')]
            lines.append(f'TWEXAPI_KEY={shlex.quote(api_key)}')
            env_file.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            env_file.chmod(0o600)
        
        print("\n✅ 配置文件创建成功: config/config.json")
        if api_key:
            print("✅ TwexAPI 密钥已保存到 .env")
        print("\n🔧 下一步:")
        print("1. 检查配置文件内容是否正确")
        print("2. 运行测试: python main.py --mode test")
        print("3. 开始使用: ./start_service.sh once")
        
        return True
        
    except Exception as e:
        print(f"❌ 保存配置文件失败: {e}")
        return False

def reset_config():
    """重置配置文件到模板状态"""
    config_dir = Path("config")
    template_file = config_dir / "config.json.template"
    config_file = config_dir / "config.json"
    
    if not template_file.exists():
        print("❌ 模板文件不存在")
        return False
    
    try:
        shutil.copy2(template_file, config_file)
        print("✅ 配置文件已重置为模板状态")
        return True
    except Exception as e:
        print(f"❌ 重置失败: {e}")
        return False

def main():
    """主函数"""
    import sys
    
    if len(sys.argv) > 1 and sys.argv[1] == "reset":
        reset_config()
    else:
        setup_config()

if __name__ == "__main__":
    main()
